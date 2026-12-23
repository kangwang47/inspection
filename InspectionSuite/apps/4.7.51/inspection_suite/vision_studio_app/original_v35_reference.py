# -*- coding: utf-8 -*-
"""PLA/PLB二装置VISION对照工具 V2 - 日本語版"""
import csv, os, re, time, json, threading, shutil, tkinter as tk, zipfile, io, subprocess, sys, importlib
from pathlib import Path
from tkinter import ttk, filedialog, messagebox
try:
    from PIL import Image, ImageTk
except ImportError:
    Image = ImageTk = None

CAP, NCOL, NROW = 500, 20, 25

def pallet_position(row_index, col_index):
    if row_index % 2 == 0:
        return row_index * NCOL + col_index + 1
    return (row_index + 1) * NCOL - col_index

def pallet_physical_column(position):
    row_index = (position - 1) // NCOL
    offset = (position - 1) % NCOL
    return offset + 1 if row_index % 2 == 0 else NCOL - offset
DATE_RE = re.compile(r'^\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}:\d{3}$')
K15_RE = re.compile(r'(\d{15})')
PIC_RE = re.compile(r'[_-]([1-4])$')
PIC_EXT = {'.jpg','.jpeg','.png','.bmp','.tif','.tiff','.webp','.gif'}

TXT = {
'zh': {'lang':'言語','load':'读取数据','old':'旧CSV（照片定位）','new':'新VISION CSV','pics':'照片文件夹','choose':'选择','clear_b':'清除空白','clear_r':'清除反转','final_b':'查看最终空白','record':'记录','need':'需要空白','set':'已设置','reverse':'反转行','review':'检查结果复核','compare':'生成对照','export':'导出结果','all_export':'导出全部修正CSV','summary':'综合统计','valid':'両装置有効','same':'一致','diff':'不一致','rate':'一致率','gray_rate':'排除GRAY一致率','manual':'人工判定','blank':'空白状态','tools':'NGツール','d1ts':'设备1照片时间戳','d2ts':'设备2照片时间戳','d1res':'设备1新判定','d2res':'设备2新判定','row':'行','col':'列','no_pic':'画像なし','not_loaded':'尚未读取'},
'ja': {'lang':'言語','load':'データ読込','old':'旧CSV（画像位置基準）','new':'新VISION CSV','pics':'画像フォルダ','choose':'参照','clear_b':'欠損クリア','clear_r':'反転クリア','final_b':'最終欠損確認','record':'レコード','need':'必要欠損','set':'設定済','reverse':'反転行','review':'検査結果レビュー','compare':'比較実行','export':'結果出力','all_export':'全修正CSV出力','summary':'総合統計','valid':'両装置有効','same':'一致','diff':'不一致','rate':'一致率','gray_rate':'GRAY除外後一致率','manual':'人判定','blank':'欠損状態','tools':'NGツール','d1ts':'装置1画像時刻','d2ts':'装置2画像時刻','d1res':'装置1新判定','d2res':'装置2新判定','row':'行','col':'列','no_pic':'画像なし','not_loaded':'未読込'}
}

def detect_encoding(path):
    raw=Path(path).read_bytes()
    for e in ('cp932','utf-8-sig','shift_jis','utf-8','gb18030'):
        try: raw.decode(e); return e
        except UnicodeDecodeError: pass
    return 'cp932'

def image_key(ts):
    m=re.match(r'(\d{4})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2}):(\d{2}):(\d{3})',ts)
    return '' if not m else m.group(1)[2:]+''.join(m.groups()[1:])

def first_overall_result(row, ts_index):
    """时间戳右侧第一个OK/NG，兼容A/B不同列结构。"""
    for i in range(ts_index+1,len(row)):
        v=str(row[i]).strip().upper()
        if v in ('OK','NG'): return v, i
    return '', None

def is_aggregate_judgement_tool(name):
    """部位内の複数ツールをAND/OR集約した総合判定は、調整対象ツールとして数えない。"""
    text=str(name or '').strip()
    if not text:return False
    return text.startswith('処理結果出力演算_') or ('処理結果出力演算' in text and '総合判定' in text)

def analyze_ng_tools(row):
    """解析NG工具，并把固定重复4次的同名工具按出现顺序对应到画像1～4。

    例如同一Sample内「傷/異物検査_TUBE_汎用黒_V」が4回出现时：
      第1个工具块 -> 日期_1 / 画像1
      第2个工具块 -> 日期_2 / 画像2
      第3个工具块 -> 日期_3 / 画像3
      第4个工具块 -> 日期_4 / 画像4

    只出现1次、2次或非4次的NG工具无法可靠对应某一张图片，作为共通NG处理。
    """
    vals=[str(x).strip() for x in row]
    blocks=[];i=0
    while i<len(vals):
        if vals[i].upper()!='R':i+=1;continue
        j=i+1
        while j<len(vals) and vals[j].upper()!='R':j+=1
        block=vals[i:j];name=block[4] if len(block)>4 else ''
        if name and not is_aggregate_judgement_tool(name):
            blocks.append((name,any(x.upper()=='NG' for x in block)))
        i=j
    totals={}
    for name,_ in blocks:totals[name]=totals.get(name,0)+1
    occurrence={};all_ng=[];image_ng={1:[],2:[],3:[],4:[]};common_ng=[]
    for name,is_ng in blocks:
        occurrence[name]=occurrence.get(name,0)+1
        if not is_ng:continue
        if name not in all_ng:all_ng.append(name)
        if totals.get(name)==4:
            image_no=occurrence[name]
            if name not in image_ng[image_no]:image_ng[image_no].append(name)
        elif name not in common_ng:
            common_ng.append(name)
    return {'tools':all_ng,'image_tools':image_ng,'common_tools':common_ng}

def ng_tools(row):
    return analyze_ng_tools(row)['tools']

def read_csv(path):
    enc=detect_encoding(path)
    with open(path,'r',encoding=enc,errors='replace',newline='') as f: rows=list(csv.reader(f))
    rec=[]
    for row in rows:
        ti=next((i for i,x in enumerate(row) if DATE_RE.fullmatch(str(x).strip().replace('\ufeff',''))),None)
        if ti is None: continue
        ts=str(row[ti]).strip().replace('\ufeff',''); result,ri=first_overall_result(row,ti)
        tool_info=analyze_ng_tools(row)
        rec.append({'row':row[:],'ts':ts,'key':image_key(ts),'result':result,'result_col':ri,
                    'tools':tool_info['tools'],'image_tools':tool_info['image_tools'],
                    'common_tools':tool_info['common_tools']})
    if not rec: raise ValueError('タイムスタンプ付きレコードが見つかりません。')
    if len(rec)>CAP: raise ValueError(f'レコード数が500を超えています： {len(rec)}')
    return {'path':path,'encoding':enc,'rows':rows,'records':rec,'width':max(map(len,rows),default=1)}

def scan_pics(root):
    groups={}
    for base,_,names in os.walk(root):
        for name in names:
            if Path(name).suffix.lower() not in PIC_EXT: continue
            stem=Path(name).stem; km=K15_RE.search(stem); nm=PIC_RE.search(stem)
            if km and nm: groups.setdefault(km.group(1),{})[int(nm.group(1))]=os.path.join(base,name)
    return groups

def align_old_new_records(old_records, new_records, photo_index):
    """把旧CSV和新VISION CSV按顺序配对成items列表（长度=旧CSV记录数）。
    两边记录数相同时直接顺序配对，跟以前一样。
    数量不同时：旧CSV的顺序是权威顺序，沿着它走——旧CSV里"有照片"的记录才消耗一条新CSV记录，
    "没照片"的记录直接在这个位置插入空位（None），跟托盘上完全空的位置一样处理。
    如果旧CSV里"有照片"的记录数和新CSV记录数对不上，说明没法用"无照片=空白"解释这个差异，报错提示。"""
    if len(old_records)==len(new_records):
        return [
            {'old':old_rec,'new':new_rec,'pics':photo_index.get(old_rec['key'],{})}
            for old_rec,new_rec in zip(old_records,new_records)
        ]
    has_photo_count=sum(1 for rec in old_records if photo_index.get(rec['key']))
    if has_photo_count!=len(new_records):
        raise ValueError(
            f'旧/新CSV记录数不同({len(old_records)}/{len(new_records)})，'
            f'且旧CSV中"有照片"的记录数({has_photo_count})也和新CSV记录数对不上，'
            '无法按"无照片=空白"自动对齐，请检查照片文件夹或CSV是否配对正确。'
        )
    items=[];it=iter(new_records)
    for rec in old_records:
        if photo_index.get(rec['key']):
            items.append({'old':rec,'new':next(it),'pics':photo_index.get(rec['key'],{})})
        else:
            items.append(None)  # 无照片：整条按空位处理，不占用新CSV记录
    return items

class Lane:
    def __init__(self,name):
        self.name=name; self.old=self.new=None; self.items=[]; self.blanks=set(); self.rev=set(); self.final=[]
    @property
    def need(self): return CAP-len(self.items)
    def build(self):
        if not self.items: raise ValueError(self.name+' not loaded')
        if len(self.blanks)!=self.need: raise ValueError(f'{self.name}: blank {len(self.blanks)}/{self.need}')
        it=iter(self.items); slots=[]
        for pos in range(1,CAP+1): slots.append(None if pos in self.blanks else next(it,None))
        if list(it): raise ValueError(self.name+' overflow')
        for r in sorted(self.rev):
            a=r*NCOL; slots[a:a+NCOL]=list(reversed(slots[a:a+NCOL]))
        self.final=slots; return slots

class Editor:
    def __init__(self,parent,lane,app):
        self.lane=lane; self.app=app; self.ov=tk.StringVar();self.nv=tk.StringVar();self.pv=tk.StringVar();self.info=tk.StringVar();self.reverse_input=tk.StringVar();self.btn={};self.rvars=[]
        self.frame=ttk.Frame(parent,padding=8);self.frame.pack(fill='both',expand=True);self.build()
    def t(self,k): return TXT[self.app.lang.get()][k]
    def build(self):
        self.input=ttk.LabelFrame(self.frame,text=self.lane.name);self.input.pack(fill='x');self.input.columnconfigure(1,weight=1)
        self.labels=[];self.pickbtn=[]
        for r,(key,var,folder) in enumerate((('old',self.ov,0),('new',self.nv,0),('pics',self.pv,1))):
            lab=ttk.Label(self.input,text=self.t(key),width=18);lab.grid(row=r,column=0,padx=4,pady=3,sticky='w');self.labels.append((lab,key))
            ttk.Entry(self.input,textvariable=var).grid(row=r,column=1,padx=4,pady=3,sticky='ew')
            b=ttk.Button(self.input,text=self.t('choose'),command=lambda v=var,d=folder:self.pick(v,d));b.grid(row=r,column=2,padx=4);self.pickbtn.append(b)
        self.loadbtn=ttk.Button(self.input,text='再読込',command=self.load);self.loadbtn.grid(row=0,column=3,rowspan=3,padx=6,sticky='ns')
        bar=ttk.Frame(self.frame);bar.pack(fill='x',pady=5);ttk.Label(bar,textvariable=self.info).pack(side='left')
        self.cb=ttk.Button(bar,text=self.t('clear_b'),command=self.clear_blanks);self.cb.pack(side='right')
        self.cr=ttk.Button(bar,text=self.t('clear_r'),command=self.clear_rev);self.cr.pack(side='right',padx=4)
        self.fb=ttk.Button(bar,text=self.t('final_b'),command=self.final_blanks);self.fb.pack(side='right')
        quick=ttk.Frame(self.frame);quick.pack(fill='x',pady=(0,4))
        ttk.Label(quick,text='反転行一括選択：').pack(side='left')
        self.reverse_entry=ttk.Entry(quick,textvariable=self.reverse_input,width=22)
        self.reverse_entry.pack(side='left',padx=4)
        self.reverse_entry.bind('<Return>',lambda event:self.apply_reverse_text())
        ttk.Button(quick,text='適用',command=self.apply_reverse_text).pack(side='left')
        ttk.Button(quick,text='奇数行',command=lambda:self.set_reverse_preset('odd')).pack(side='left',padx=2)
        ttk.Button(quick,text='偶数行',command=lambda:self.set_reverse_preset('even')).pack(side='left',padx=2)
        ttk.Button(quick,text='全選択',command=lambda:self.set_reverse_preset('all')).pack(side='left',padx=2)
        ttk.Button(quick,text='全解除',command=lambda:self.set_reverse_preset('none')).pack(side='left',padx=2)
        ttk.Label(quick,text='例: 1,3,5-10').pack(side='left',padx=8)
        wrap=ttk.Frame(self.frame);wrap.pack(fill='both',expand=True);canvas=tk.Canvas(wrap,highlightthickness=0);ys=ttk.Scrollbar(wrap,orient='vertical',command=canvas.yview);xs=ttk.Scrollbar(wrap,orient='horizontal',command=canvas.xview);canvas.configure(yscrollcommand=ys.set,xscrollcommand=xs.set);canvas.grid(row=0,column=0,sticky='nsew');ys.grid(row=0,column=1,sticky='ns');xs.grid(row=1,column=0,sticky='ew');wrap.rowconfigure(0,weight=1);wrap.columnconfigure(0,weight=1)
        grid=ttk.Frame(canvas);canvas.create_window((0,0),window=grid,anchor='nw');grid.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all')))
        for r in range(NROW):
            v=tk.BooleanVar();self.rvars.append(v);c=ttk.Checkbutton(grid,text=f'{r+1:02d} {self.t("reverse")}',variable=v,command=lambda rr=r:self.toggle_rev(rr));c.grid(row=r,column=0,sticky='w')
            for q in range(NCOL):
                p=pallet_position(r,q);b=tk.Button(grid,width=8,height=3,text=str(p),command=lambda pp=p:self.toggle_blank(pp));b.grid(row=r,column=q+1,padx=1,pady=1);self.btn[p]=b
        self.refresh()
    def relabel(self):
        self.input.configure(text=self.lane.name)
        for lab,key in self.labels:lab.configure(text=self.t(key))
        for b in self.pickbtn:b.configure(text=self.t('choose'))
        self.loadbtn.configure(text='再読込');self.cb.configure(text=self.t('clear_b'));self.cr.configure(text=self.t('clear_r'));self.fb.configure(text=self.t('final_b'))
    def sync_reverse_vars(self):
        for i,var in enumerate(self.rvars):
            var.set(i in self.lane.rev)
        self.reverse_input.set(','.join(str(i+1) for i in sorted(self.lane.rev)))

    def parse_reverse_rows(self, value):
        rows=set()
        value=value.replace('，',',').replace('－','-').replace('〜','-').replace('~','-')
        for part in value.split(','):
            part=part.strip()
            if not part:continue
            if '-' in part:
                a,b=part.split('-',1);a=int(a);b=int(b)
                if a>b:a,b=b,a
                rows.update(range(a,b+1))
            else:
                rows.add(int(part))
        invalid=sorted(x for x in rows if x<1 or x>25)
        if invalid:
            raise ValueError(f'行番号は1～25で指定してください： {invalid}')
        return {x-1 for x in rows}

    def apply_reverse_text(self):
        try:
            self.lane.rev=self.parse_reverse_rows(self.reverse_input.get())
            self.sync_reverse_vars();self.refresh();self.app.changed()
        except Exception as exc:
            messagebox.showerror('Error',str(exc))

    def set_reverse_preset(self, mode):
        if mode=='all':self.lane.rev=set(range(25))
        elif mode=='odd':self.lane.rev={i for i in range(25) if (i+1)%2==1}
        elif mode=='even':self.lane.rev={i for i in range(25) if (i+1)%2==0}
        else:self.lane.rev=set()
        self.sync_reverse_vars();self.refresh();self.app.changed()

    def load_old_and_photos_only(self):
        old_path=self.ov.get().strip();photo_path=self.pv.get().strip()
        if not os.path.isfile(old_path):
            raise ValueError(f'旧CSVが見つかりません： {old_path}')
        if not os.path.isdir(photo_path):
            raise ValueError(f'画像フォルダーが見つかりません： {photo_path}')
        old=read_csv(old_path);photo_index=scan_pics(photo_path)
        self.lane.old=old
        self.lane._photo_index=photo_index
        self.lane.new=None;self.lane.items=[];self.lane.final=[]
        matched=sum(1 for rec in old['records'] if photo_index.get(rec['key']))
        complete=sum(1 for rec in old['records'] if len(photo_index.get(rec['key'],{}))==4)
        self.info.set(f'旧CSV:{len(old["records"])} | 画像セット：{matched} | 4枚完備：{complete} | 新CSV待ち')

    def bind_new_csv_to_loaded_old(self):
        if not self.lane.old:
            raise ValueError('旧CSVと画像を先に読み込んでください。')
        new_path=self.nv.get().strip()
        if not os.path.isfile(new_path):
            raise ValueError(f'新VISION CSVが見つかりません： {new_path}')
        new=read_csv(new_path)
        old=self.lane.old
        photo_index=getattr(self.lane,'_photo_index',scan_pics(self.pv.get().strip()))
        self.lane.new=new
        self.lane.items=align_old_new_records(old['records'],new['records'],photo_index)
        if len(self.lane.blanks)>self.lane.need:
            raise ValueError(f'保存済み欠損位置が多すぎます： {len(self.lane.blanks)}，現在必要：{self.lane.need}')
        self.sync_reverse_vars();self.refresh()

    def pick(self,var,folder):
        selected=filedialog.askdirectory(title='画像フォルダを選択') if folder else filedialog.askopenfilename(title='CSVファイルを選択',filetypes=[('CSV','*.csv'),('すべてのファイル','*.*')])
        if not selected:
            return
        var.set(selected)
        # ファイル／フォルダー選択後、必要な3項目が揃った時点で自動読込。
        # 基準設定で旧CSVと画像が読込済みの場合は、新VISION CSVを選ぶだけで処理する。
        self.frame.after_idle(self.try_auto_load)

    def try_auto_load(self):
        old_path=self.ov.get().strip()
        new_path=self.nv.get().strip()
        photo_path=self.pv.get().strip()
        if not (old_path and new_path and photo_path):
            return
        if not os.path.isfile(old_path) or not os.path.isfile(new_path) or not os.path.isdir(photo_path):
            return
        signature=(old_path,new_path,photo_path)
        if getattr(self,'_last_auto_load_signature',None)==signature:
            return
        self._last_auto_load_signature=signature
        self.info.set('自動読込中...')
        self.load(auto_mode=True)

    def load(self, auto_mode=False):
        try:
            if self.lane.old and self.lane.old.get('path')==self.ov.get().strip() and hasattr(self.lane,'_photo_index'):
                self.bind_new_csv_to_loaded_old()
            else:
                old,new=read_csv(self.ov.get()),read_csv(self.nv.get())
                pics=scan_pics(self.pv.get());self.lane.old,self.lane.new=old,new;self.lane._photo_index=pics
                self.lane.items=align_old_new_records(old['records'],new['records'],pics)
                if not self.lane.blanks:self.lane.blanks.clear()
                self.sync_reverse_vars();self.refresh()
            self.app.changed()
            self.info.set(f'読込完了：{len(self.lane.items)}件')
        except Exception as e:
            self._last_auto_load_signature=None
            messagebox.showerror('読込エラー',str(e))
    def toggle_blank(self,p):
        if not self.lane.items:return
        if p in self.lane.blanks:self.lane.blanks.remove(p)
        elif len(self.lane.blanks)<self.lane.need:self.lane.blanks.add(p)
        self.refresh_positions_chunked(p);self.info.set(f'{self.t("record")}:{len(self.lane.items)} | {self.t("need")}:{self.lane.need} | {self.t("set")}:{len(self.lane.blanks)} | {self.t("reverse")}:{len(self.lane.rev)}');self.app.changed()
    def refresh_positions_chunked(self,start=1):
        token=getattr(self,'_refresh_token',0)+1;self._refresh_token=token
        def step(pos):
            if token!=self._refresh_token:return
            end=min(CAP+1,pos+80)
            for current in range(pos,end):self.refresh_position(current)
            if end<=CAP:self.frame.after_idle(lambda:step(end))
        step(max(1,start))
    def refresh_position(self,p):
        if not self.lane.items or p not in self.btn:return
        item_index=p-1-sum(1 for blank in self.lane.blanks if blank<p)
        x=None if p in self.lane.blanks or item_index<0 or item_index>=len(self.lane.items) else self.lane.items[item_index]
        b=self.btn[p]
        if p in self.lane.blanks:txt=f'{p}\nBLANK';color='#b9d5ea'
        elif x:txt=f'{p}\n{x["old"]["ts"].split()[-1]}\n{x["new"]["result"]}';color='#ffd9d9' if x['new']['result']=='NG' else 'SystemButtonFace'
        else:txt=f'{p}\n-';color='#ddd'
        b.configure(text=txt,bg=color)
    def toggle_rev(self,r):
        if self.rvars[r].get():self.lane.rev.add(r)
        else:self.lane.rev.discard(r)
        self.sync_reverse_vars();self.app.changed()
    def clear_blanks(self):self.lane.blanks.clear();self.refresh();self.app.changed()
    def clear_rev(self):self.lane.rev.clear();self.sync_reverse_vars();self.app.changed()
    def refresh(self):
        t=TXT[self.app.lang.get()]; self.info.set(f'{t["record"]}:{len(self.lane.items)} | {t["need"]}:{self.lane.need if self.lane.items else 0} | {t["set"]}:{len(self.lane.blanks)} | {t["reverse"]}:{len(self.lane.rev)}')
        if not self.lane.items:return
        it=iter(self.lane.items);slots=[None if p in self.lane.blanks else next(it,None) for p in range(1,CAP+1)]
        for p,b in self.btn.items():
            x=slots[p-1]
            if p in self.lane.blanks:txt=f'{p}\nBLANK';color='#b9d5ea'
            elif x:txt=f'{p}\n{x["old"]["ts"].split()[-1]}\n{x["new"]["result"]}';color='#ffd9d9' if x['new']['result']=='NG' else 'SystemButtonFace'
            else:txt=f'{p}\n-';color='#ddd'
            b.configure(text=txt,bg=color)
    def final_blanks(self):
        try:a=self.lane.build();messagebox.showinfo(self.t('final_b'),', '.join(str(i+1) for i,x in enumerate(a) if x is None))
        except Exception as e:messagebox.showwarning('Info',str(e))

class Review:
    def __init__(self,parent,name,l1,l2,app):
        self.name=name;self.l1=l1;self.l2=l2;self.app=app;self.samples=[];self.refs=[[None]*4 for _ in range(2)];self.image_paths=[[None]*4 for _ in range(2)];self.resize_jobs=[[None]*4 for _ in range(2)];self.image_tokens=[[0]*4 for _ in range(2)];self._image_cache={};self._image_cache_order=[];self._show_job=None;self.manual_overrides={};self._load_gray_memory();self.stats={'valid':0,'same':0,'gray_valid':0,'gray_same':0};self.frame=ttk.Frame(parent,padding=8);self.frame.pack(fill='both',expand=True);self.build()
    def t(self,k):return TXT[self.app.lang.get()][k]
    def build(self):
        bar=ttk.Frame(self.frame);bar.pack(fill='x');self.runbtn=ttk.Button(bar,text=self.t('compare'),command=self.run);self.runbtn.pack(side='left');self.expbtn=ttk.Button(bar,text=self.t('export'),command=self.export);self.expbtn.pack(side='left',padx=4)
        self.toolstatbtn=ttk.Button(bar,text='NGツール統計',command=self.show_ng_tool_statistics);self.toolstatbtn.pack(side='left',padx=4)
        self.graysetbtn=ttk.Button(bar,text='GRAY記憶設定',command=self.show_gray_memory_settings);self.graysetbtn.pack(side='left',padx=4)
        self.rate=tk.StringVar(value='0.00%');self.detail=tk.StringVar();ttk.Label(bar,textvariable=self.rate,font=('',16,'bold')).pack(side='right');ttk.Label(bar,textvariable=self.detail).pack(side='right',padx=12)
        pan=ttk.PanedWindow(self.frame,orient='horizontal');pan.pack(fill='both',expand=True,pady=5);left,right=ttk.Frame(pan),ttk.Frame(pan);pan.add(left,weight=1);pan.add(right,weight=1);self.pan=pan;pan.bind('<Configure>',self._keep_pan_split_even)
        cols=('no','row','col','t1','j1','t2','j2','manual','same','blank','tools');self.cols=cols
        # Treeviewは必ずスクロール用Frameの直接の子として生成する。
        # 旧版はparent=leftのTreeviewを子Frame内へgridしようとしたため、表本体が表示されなかった。
        tree_area=ttk.Frame(left)
        tree_area.pack(fill='both',expand=True)
        tree_area.rowconfigure(1,weight=1)
        tree_area.columnconfigure(0,weight=1)
        self.tree=ttk.Treeview(tree_area,columns=cols,show='headings',selectmode='extended')
        self.set_heads()
        for c in cols:self.tree.column(c,width=155 if c in ('t1','t2') else (260 if c=='tools' else 65),stretch=False)
        self.tree_xscroll=ttk.Scrollbar(
            tree_area,orient='horizontal',command=self.tree.xview,
            style='Large.Horizontal.TScrollbar'
        )
        self.tree_yscroll=ttk.Scrollbar(
            tree_area,orient='vertical',command=self.tree.yview,
            style='Large.Vertical.TScrollbar'
        )
        self.tree.configure(xscrollcommand=self.tree_xscroll.set,yscrollcommand=self.tree_yscroll.set)
        self.tree_xscroll.grid(row=0,column=0,sticky='ew')
        self.tree.grid(row=1,column=0,sticky='nsew')
        self.tree_yscroll.grid(row=1,column=1,sticky='ns')
        self.tree.bind('<<TreeviewSelect>>',self.schedule_show);self.tree.bind('<Key-1>',lambda e:self.manual('OK'));self.tree.bind('<Key-2>',lambda e:self.manual('NG'));self.tree.bind('<Key-3>',lambda e:self.manual('GRAY'));self.tree.tag_configure('bad',background='#ffd9d9',foreground='#cc0000',font=('',9,'bold'));self.tree.tag_configure('blank',background='#dceaf3');self.tree.tag_configure('gray',background='#eee');self.tree.tag_configure('dirt',background='#ffe2a8')
        m=ttk.Frame(right);m.pack(fill='x');self.manlab=ttk.Label(m,text=self.t('manual'));self.manlab.pack(side='left');[ttk.Button(m,text=x,command=lambda v=x:self.manual(v)).pack(side='left') for x in ('OK','NG','GRAY')]
        self.allpics=ttk.Frame(right);self.allpics.pack(fill='both',expand=True);self.piclabels=[]
        for d in range(2):
            box=ttk.LabelFrame(self.allpics,text=f'Device {d+1} {self.name}')
            box.grid(row=d,column=0,sticky='nsew',padx=3,pady=3);labs=[]
            for i in range(4):
                lab=tk.Label(box,text=f'Image {i+1}',bg='#eee',relief='solid',bd=1,anchor='center')
                lab.grid(row=i//2,column=i%2,sticky='nsew',padx=2,pady=2)
                lab.bind('<Configure>',lambda event,dd=d,ii=i:self.schedule_image_render(dd,ii))
                labs.append(lab)
            for i in range(2):
                box.rowconfigure(i,weight=1,uniform=f'd{d}r')
                box.columnconfigure(i,weight=1,uniform=f'd{d}c')
            self.piclabels.append(labs)
        self.allpics.columnconfigure(0,weight=1)
        self.allpics.rowconfigure(0,weight=1,uniform='devices')
        self.allpics.rowconfigure(1,weight=1,uniform='devices')
    def _keep_pan_split_even(self,event=None):
        old_job=getattr(self,'_pan_resize_job',None)
        if old_job:
            try:self.frame.after_cancel(old_job)
            except Exception:pass
        self._pan_resize_job=self.frame.after(90,self._apply_pan_split_even)
    def _apply_pan_split_even(self):
        self._pan_resize_job=None
        w=self.pan.winfo_width()
        if w>20:
            target=w//2
            try:
                if abs(self.pan.sashpos(0)-target)>3:self.pan.sashpos(0,target)
            except Exception:pass
    def set_heads(self):
        h=['No.',self.t('row'),self.t('col'),self.t('d1ts'),self.t('d1res'),self.t('d2ts'),self.t('d2res'),self.t('manual'),self.t('same'),self.t('blank'),self.t('tools')]
        for c,x in zip(self.cols,h):self.tree.heading(c,text=x)
    def relabel(self):self.runbtn.configure(text=self.t('compare'));self.expbtn.configure(text=self.t('export'));self.manlab.configure(text=self.t('manual'));self.set_heads();self.calc()
    def clear(self):self.samples=[];self.tree.delete(*self.tree.get_children());self.stats={'valid':0,'same':0,'gray_valid':0,'gray_same':0};self.calc();self.app.summary()
    def _sample_key(self, x, y):
        """用两侧原始时间戳组成的身份标识：只要没有重新读取CSV，重跑“生成对照”、
        调整空白/反转甚至清空重建，都不会变，用来让人工判定（尤其GRAY）持久生效。"""
        if not x or not y:
            return None
        return (x['old']['ts'], y['old']['ts'])
    def _gray_memory_path(self):
        """记忆文件跟脚本放在一起，按PLA/PLB分组各存一份，这样不管从哪个CSV读取都能找到。"""
        base=Path(__file__).resolve().parent
        safe_name=re.sub(r'[^0-9A-Za-z_\-]+','_',self.name) or 'group'
        return base/f'gray_memory_{safe_name}.json'
    def _load_gray_memory(self):
        self.gray_positions=set();self.gray_folder=''
        try:
            path=self._gray_memory_path()
            if path.is_file():
                data=json.loads(path.read_text(encoding='utf-8-sig'))
                self.gray_positions={int(x) for x in data.get('positions',[]) if 1<=int(x)<=CAP}
                self.gray_folder=data.get('folder','') or ''
        except Exception:
            pass  # 记忆文件缺失/损坏时不阻塞主流程，当作空记忆处理
    def _save_gray_memory(self):
        try:
            data={'positions':sorted(self.gray_positions),'folder':self.gray_folder or ''}
            self._gray_memory_path().write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
        except Exception:
            pass  # 只读文件系统等异常情况下静默失败，不影响人工判定本身
    def _copy_gray_photos(self, sample):
        """把这条GRAY样本设备1/设备2最多8张照片复制进GRAY文件夹，文件名带位置号方便识别；
        同名文件已存在则跳过，不会重复占用磁盘。"""
        if not self.gray_folder:
            return
        try:
            dest=Path(self.gray_folder);dest.mkdir(parents=True,exist_ok=True)
        except Exception:
            return
        no=sample.get('no')
        for dev_label,item in (('D1',sample.get('x')),('D2',sample.get('y'))):
            if not item:
                continue
            for idx,path in sorted((item.get('pics') or {}).items()):
                if not path or not os.path.isfile(path):
                    continue
                try:
                    target=dest/f'{no:03d}_{dev_label}_{idx}_{Path(path).name}'
                    if not target.exists():
                        shutil.copy2(path,target)
                except Exception:
                    pass
    def show_gray_memory_settings(self):
        win=tk.Toplevel(self.frame)
        win.title(f'{self.name} GRAY記憶・画像フォルダー')
        win.geometry('640x440');win.minsize(540,360)
        main=ttk.Frame(win,padding=12);main.pack(fill='both',expand=True)
        ttk.Label(
            main,
            text='跨CSV记忆的GRAY位置：托盘上的某个物理位置一旦被人工判过GRAY，下次读取一批全新的CSV时，'
                 '同一位置会自动沿用GRAY——直到你在新数据里手动把它改判成OK/NG为止。',
            wraplength=600,justify='left'
        ).pack(anchor='w')
        row=ttk.Frame(main);row.pack(fill='x',pady=(10,4))
        ttk.Label(row,text='GRAY画像保存フォルダー：').pack(side='left')
        folder_var=tk.StringVar(value=self.gray_folder or '')
        entry=ttk.Entry(row,textvariable=folder_var);entry.pack(side='left',fill='x',expand=True,padx=4)
        def choose_folder():
            p=filedialog.askdirectory()
            if p:
                folder_var.set(p);self.gray_folder=p;self._save_gray_memory()
        ttk.Button(row,text='参照',command=choose_folder).pack(side='left')
        ttk.Label(main,text='フォルダー設定後、人判定でGRAYを選択した場合、または新CSVでGRAY記憶を適用した場合、該当画像を自動コピーします（重複コピーなし）。',foreground='#555').pack(anchor='w',pady=(0,8))

        count_var=tk.StringVar(value=f'記憶中のGRAY位置数：{len(self.gray_positions)}')
        ttk.Label(main,textvariable=count_var,font=('',10,'bold')).pack(anchor='w')
        box=tk.Text(main,height=8,wrap='word',font=('Consolas',10))
        box.pack(fill='both',expand=True,pady=(4,0))
        box.insert('end',', '.join(map(str,sorted(self.gray_positions))) or 'なし')
        box.configure(state='disabled')

        def clear_memory():
            if not self.gray_positions:
                return
            if messagebox.askyesno('确认 / 確認','記憶済みのGRAY位置をすべて消去しますか？（コピー済み画像には影響しません）'):
                self.gray_positions.clear();self._save_gray_memory()
                count_var.set(f'記憶中のGRAY位置数：{len(self.gray_positions)}')
                box.configure(state='normal');box.delete('1.0','end');box.insert('end','なし');box.configure(state='disabled')
        ttk.Button(main,text='GRAY位置記憶をクリア',command=clear_memory).pack(anchor='e',pady=(8,0))
    def run(self):
        try:a,b=self.l1.build(),self.l2.build()
        except Exception as e:messagebox.showwarning('Info',str(e));return
        self.samples=[]
        for i,(x,y) in enumerate(zip(a,b),1):
            j1=x['new']['result'] if x else '';j2=y['new']['result'] if y else '';valid=x is not None and y is not None and j1 in ('OK','NG') and j2 in ('OK','NG')
            pics1=x.get('pics',{}) if x else {};pics2=y.get('pics',{}) if y else {}
            missing_side=valid and (len(pics1)==0 or len(pics2)==0)
            if valid and len(pics1)==0 and len(pics2)==0:auto_reason='BOTH_NO_PHOTO'
            elif valid and len(pics1)==0:auto_reason='D1_NO_PHOTO'
            elif valid and len(pics2)==0:auto_reason='D2_NO_PHOTO'
            else:auto_reason=''
            transport_dirt=valid and j1=='OK' and j2=='NG'
            initial_manual='搬送汚れ' if transport_dirt else ('GRAY' if missing_side else '')
            manual_value=initial_manual;excluded=transport_dirt;auto_gray_display=missing_side;auto_reason_display=auto_reason;came_from_memory=False
            if valid:
                override=self.manual_overrides.get(self._sample_key(x,y))
                if override:
                    manual_value=override;excluded=False;transport_dirt=False  # 人工判定优先于自动的搬送汚れ/GRAY推断
                    if override!='GRAY':auto_gray_display=False;auto_reason_display=''
                    else:came_from_memory=True
                elif i in self.gray_positions:
                    # 同一物理托盘位置之前被人工判过GRAY：即使这是一批全新的CSV（时间戳对不上），
                    # 也沿用GRAY，直到用户在这批新数据里手动改判。
                    manual_value='GRAY';excluded=False;transport_dirt=False;auto_gray_display=False;auto_reason_display='';came_from_memory=True
            sample={'no':i,'x':x,'y':y,'j1':j1,'j2':j2,'valid':valid,'same':valid and j1==j2,'manual':manual_value,'auto_gray':auto_gray_display,'auto_gray_reason':auto_reason_display,'transport_dirt':transport_dirt,'excluded':excluded}
            self.samples.append(sample)
            if came_from_memory and manual_value=='GRAY':
                self._copy_gray_photos(sample)
        self.refresh()
    def refresh(self):
        """Treeviewを分割描画し、500行追加中もUIを応答可能に保つ。"""
        self._refresh_generation=getattr(self,'_refresh_generation',0)+1
        generation=self._refresh_generation
        self.tree.delete(*self.tree.get_children())
        samples=list(self.samples)
        self.runbtn.configure(state='disabled')
        self.detail.set(f'一覧を更新中... 0/{len(samples)}')
        def insert_chunk(start_index):
            if generation!=self._refresh_generation:return
            end_index=min(len(samples),start_index+60)
            rows=[]
            for s in samples[start_index:end_index]:
                x,y=s['x'],s['y']
                blank='搬送汚れ' if s.get('transport_dirt') else ('BOTH' if not x and not y else ('MISMATCH' if bool(x)!=bool(y) else (s.get('auto_gray_reason','') if s.get('auto_gray') else '')))
                tls=('D1:'+','.join(x['new']['tools']) if x and x['new']['tools'] else '')+(' D2:'+','.join(y['new']['tools']) if y and y['new']['tools'] else '')
                tag='dirt' if s.get('transport_dirt') else ('blank' if blank else ('gray' if s['manual']=='GRAY' else ('bad' if s['valid'] and not s['same'] else '')))
                rows.append((str(s['no']-1),(s['no'],(s['no']-1)//20+1,pallet_physical_column(s['no']),x['old']['ts'] if x else '',s['j1'],y['old']['ts'] if y else '',s['j2'],s['manual'],'Y' if s['same'] else '',blank,tls),tag))
            for iid,values,tag in rows:self.tree.insert('','end',iid=iid,values=values,tags=(tag,))
            if end_index<len(samples):
                self.detail.set(f'一覧を更新中... {end_index}/{len(samples)}')
                self.frame.after(1,lambda:insert_chunk(end_index))
            else:
                self.runbtn.configure(state='normal');self.calc()
        if samples:self.frame.after_idle(lambda:insert_chunk(0))
        else:self.runbtn.configure(state='normal');self.calc()
    def calc(self):
        v=[s for s in self.samples if s['valid'] and not s.get('excluded',False)];same=sum(s['same'] for s in v)
        g=[s for s in v if s['manual']!='GRAY'];gs=sum(s['same'] for s in g);gray_count=len(v)-len(g)
        excluded_count=sum(s.get('excluded',False) for s in self.samples)
        self.stats={'valid':len(v),'same':same,'gray_valid':len(g),'gray_same':gs,'excluded':excluded_count,'gray_count':gray_count}
        r=gs/len(g)*100 if g else 0  # 一致率排除GRAY（含人工判定的GRAY），不再把GRAY样本计入不一致率
        self.rate.set(f'{r:.2f}%')
        self.detail.set(f'{self.t("valid")}: {len(g)}  {self.t("same")}: {gs}  {self.t("diff")}: {len(g)-gs}  GRAY除外： {gray_count}  搬送汚れ除外： {excluded_count}')
        self.app.summary()
    def manual(self,val):
        ids=self.tree.selection()
        for iid in ids:
            if self.samples[int(iid)]['valid']:
                sample=self.samples[int(iid)];sample['manual']=val
                if val in ('OK','NG','GRAY'):
                    sample['excluded']=False
                    if val!='搬送汚れ':sample['transport_dirt']=False
                key=self._sample_key(sample.get('x'),sample.get('y'))
                if key is not None:self.manual_overrides[key]=val
                no=sample.get('no')
                if val=='GRAY':
                    if no is not None and no not in self.gray_positions:
                        self.gray_positions.add(no);self._save_gray_memory()
                    self._copy_gray_photos(sample)
                elif val in ('OK','NG') and no in self.gray_positions:
                    self.gray_positions.discard(no);self._save_gray_memory()
        self.refresh();self.tree.selection_set(ids)
    def schedule_image_render(self, device_index, image_index):
        if not hasattr(self,'resize_jobs'):return
        job=self.resize_jobs[device_index][image_index]
        if job:
            try:self.frame.after_cancel(job)
            except Exception:pass
        self.resize_jobs[device_index][image_index]=self.frame.after(80,lambda d=device_index,i=image_index:self.render_image(d,i))

    def render_image(self, device_index, image_index):
        """入口在主线程内快速返回：仅读取标签尺寸并把耗时的解码/缩放丢给后台线程，
        避免翻页时连续8张图片同步解码卡住主界面。"""
        self.resize_jobs[device_index][image_index]=None
        lab=self.piclabels[device_index][image_index]
        path=self.image_paths[device_index][image_index]
        self.image_tokens[device_index][image_index]+=1
        token=self.image_tokens[device_index][image_index]
        self.refs[device_index][image_index]=None
        if not path or not os.path.isfile(path):
            lab.configure(image='',text=f'Image {image_index+1}\n{self.t("no_pic")}')
            return
        if Image is None or ImageTk is None:
            lab.configure(image='',text='Pillow required')
            return
        width=max(80,lab.winfo_width()-10);height=max(50,lab.winfo_height()-10)
        try:mtime=os.path.getmtime(path)
        except Exception:mtime=0
        cache_key=(path,width,height,mtime)
        cached=self._cache_get(cache_key)
        if cached is not None:
            self._apply_rendered_image(device_index,image_index,cached.copy(),token);return
        threading.Thread(target=self._load_image_worker,args=(device_index,image_index,path,width,height,token,cache_key),daemon=True).start()

    def _load_image_worker(self, device_index, image_index, path, width, height, token, cache_key=None):
        """后台线程：只做解码与缩放（Pillow的解码/缩放会释放GIL），不触碰任何Tk控件。"""
        picture=None
        try:
            with Image.open(path) as source:
                try:source.draft('RGB',(width,height))  # JPEG快速降采样解码，明显减少大图解码耗时
                except Exception:pass
                converted=source.convert('RGB')
                try:resample=Image.Resampling.LANCZOS
                except AttributeError:resample=Image.LANCZOS
                converted.thumbnail((width,height),resample)
                picture=converted
        except Exception:
            picture=None
        if picture is not None and cache_key is not None:self._cache_put(cache_key,picture.copy())
        self.frame.after(0,lambda:self._apply_rendered_image(device_index,image_index,picture,token))

    def _apply_rendered_image(self, device_index, image_index, picture, token):
        """回到主线程后再创建PhotoImage并更新控件；若期间又切换了记录（token过期）则丢弃该结果。"""
        if self.image_tokens[device_index][image_index]!=token:
            return
        lab=self.piclabels[device_index][image_index]
        if picture is None:
            self.refs[device_index][image_index]=None
            lab.configure(image='',text=f'Image {image_index+1}\nError')
            return
        try:
            rendered=ImageTk.PhotoImage(picture)
        except Exception:
            self.refs[device_index][image_index]=None
            lab.configure(image='',text=f'Image {image_index+1}\nError')
            return
        self.refs[device_index][image_index]=rendered
        lab.configure(image=rendered,text='')

    def schedule_show(self,e=None):
        if self._show_job:
            try:self.frame.after_cancel(self._show_job)
            except Exception:pass
        self._show_job=self.frame.after(55,self.show)
    def _cache_get(self,key):
        return self._image_cache.get(key)
    def _cache_put(self,key,picture):
        if key in self._image_cache:return
        self._image_cache[key]=picture;self._image_cache_order.append(key)
        while len(self._image_cache_order)>64:
            old=self._image_cache_order.pop(0);self._image_cache.pop(old,None)

    def show(self,e=None):
        self._show_job=None
        ids=self.tree.selection()
        if not ids:return
        s=self.samples[int(ids[0])]
        for d,item in enumerate((s['x'],s['y'])):
            pics=item['pics'] if item else {}
            for n in range(1,5):
                self.image_paths[d][n-1]=pics.get(n)
                self.schedule_image_render(d,n-1)
    def _original_image_number_maps(self):
        """通过对象身份建立原始图片号映射，不使用已插空/反转后的最终位置。"""
        d1={id(item):index+1 for index,item in enumerate(self.l1.items)}
        d2={id(item):index+1 for index,item in enumerate(self.l2.items)}
        return d1,d2

    def collect_ng_tool_statistics(self):
        """统计NGツール，并保留各工具对应的旧CSV原始图片号。
        同时把“不一致”样本里触发NG的一侧的工具，镜像标注到另一侧对应的原始图片号上
        （另一侧本身没有报这个工具的NG，但同一物理位置的照片值得对照复核）。"""
        base_samples=[s for s in self.samples if s.get('valid') and not s.get('excluded',False)]
        nongray_samples=[s for s in base_samples if s.get('manual')!='GRAY']
        d1_numbers,d2_numbers=self._original_image_number_maps()

        def collect_raw(samples, side, number_map):
            result={}
            for sample in samples:
                item=sample.get(side)
                if not item:
                    continue
                original_no=number_map.get(id(item))
                if original_no is None:
                    continue
                mismatch=not sample.get('same',True)  # 与另一设备判定不一致
                # 同一产品内同一工具只计一次。
                for name in set(item.get('new',{}).get('tools',[]) or []):
                    name=str(name).strip()
                    if not name or is_aggregate_judgement_tool(name):
                        continue
                    entry=result.setdefault(name,{'count':0,'numbers':set(),'mismatch_numbers':set(),'mirror_numbers':set()})
                    entry['count']+=1
                    entry['numbers'].add(original_no)
                    if mismatch:
                        entry['mismatch_numbers'].add(original_no)
            return result

        def mirror(samples, src_side, dst_side, dst_number_map, dst_result):
            """按不一致结果把src_side（触发NG的一侧）的工具名，反过来登记到dst_side
            对应的原始图片号下——不计入dst的NGサンプル数/占比，只让照片和"不一致数"可见，
            方便直接翻到另一台设备当时的照片去核对/修改。"""
            for sample in samples:
                if sample.get('same',True):
                    continue
                src_item=sample.get(src_side);dst_item=sample.get(dst_side)
                if not src_item or not dst_item:
                    continue
                dst_no=dst_number_map.get(id(dst_item))
                if dst_no is None:
                    continue
                for name in set(src_item.get('new',{}).get('tools',[]) or []):
                    name=str(name).strip()
                    if not name:
                        continue
                    entry=dst_result.setdefault(name,{'count':0,'numbers':set(),'mismatch_numbers':set(),'mirror_numbers':set()})
                    entry['numbers'].add(dst_no)
                    entry['mismatch_numbers'].add(dst_no)
                    entry['mirror_numbers'].add(dst_no)

        def finalize(result):
            for entry in result.values():
                entry['numbers']=sorted(entry['numbers'])
                entry['mismatch_numbers']=sorted(entry['mismatch_numbers'])
                entry['mirror_numbers']=sorted(entry['mirror_numbers'])
            return result

        d1_base=collect_raw(base_samples,'x',d1_numbers)
        d2_base=collect_raw(base_samples,'y',d2_numbers)
        d1_nongray=collect_raw(nongray_samples,'x',d1_numbers)
        d2_nongray=collect_raw(nongray_samples,'y',d2_numbers)

        # 目前"设备1判NG/设备2判OK"是唯一会留在统计里的不一致方向（另一方向已被"搬送汚れ"规则整体排除），
        # 双向都做镜像是为了在规则调整后依然保持正确。
        mirror(base_samples,'x','y',d2_numbers,d2_base)
        mirror(base_samples,'y','x',d1_numbers,d1_base)
        mirror(nongray_samples,'x','y',d2_numbers,d2_nongray)
        mirror(nongray_samples,'y','x',d1_numbers,d1_nongray)

        for result in (d1_base,d2_base,d1_nongray,d2_nongray):
            finalize(result)

        return {
            'base_total':len(base_samples),
            'nongray_total':len(nongray_samples),
            'd1_base':d1_base,
            'd2_base':d2_base,
            'd1_nongray':d1_nongray,
            'd2_nongray':d2_nongray,
        }


    @staticmethod
    def _short_number_list(numbers, limit=22):
        text=', '.join(map(str,numbers[:limit]))
        if len(numbers)>limit:
            text+=f' ... (+{len(numbers)-limit})'
        return text

    def show_ng_tool_image_numbers(self, device, tool_name, base_entry, nongray_entry):
        win=tk.Toplevel(self.frame)
        win.title(f'{self.name} {device} - {tool_name}')
        win.geometry('760x560')
        main=ttk.Frame(win,padding=12);main.pack(fill='both',expand=True)
        ttk.Label(main,text=tool_name,font=('',13,'bold'),wraplength=720).pack(anchor='w')
        ttk.Label(main,text=f'{device}  元画像番号（欠損挿入・反転前）',font=('',10,'bold')).pack(anchor='w',pady=(10,4))
        ttk.Label(main,text='赤字は装置1と装置2の判定不一致を示します（対側装置のNGに対応する本装置画像を含む）。人による確認が必要です。\n赤字＝当該位置で装置1と装置2の判定が不一致（対側がNGを検出した場合の対応写真を含む）',foreground='#c0392b',justify='left').pack(anchor='w',pady=(0,4))
        box=tk.Text(main,height=14,wrap='word',font=('Consolas',11))
        box.pack(fill='both',expand=True)
        box.tag_configure('mismatch',foreground='#c0392b',font=('Consolas',11,'bold'))
        base_numbers=base_entry.get('numbers',[])
        base_mismatch=set(base_entry.get('mismatch_numbers',[]))
        gray_numbers=nongray_entry.get('numbers',[])
        gray_mismatch=set(nongray_entry.get('mismatch_numbers',[]))

        def insert_numbers(numbers,mismatch_set):
            if not numbers:
                box.insert('end','なし');return
            for idx,n in enumerate(numbers):
                if idx:box.insert('end',', ')
                box.insert('end',str(n),('mismatch',) if n in mismatch_set else ())

        box.insert('end',f'基本統計画像番号（不一致 {len(base_mismatch)}/{len(base_numbers)}）:\n')
        insert_numbers(base_numbers,base_mismatch)
        box.insert('end',f'\n\nGRAY除外後画像番号（不一致 {len(gray_mismatch)}/{len(gray_numbers)}）:\n')
        insert_numbers(gray_numbers,gray_mismatch)
        box.configure(state='disabled')

        def copy_numbers():
            content=(f'{tool_name}\n{device}\n'
                     f'基本画像番号： {", ".join(map(str,base_numbers))}\n'
                     f'GRAY除外後： {", ".join(map(str,gray_numbers))}')
            win.clipboard_clear();win.clipboard_append(content)
        def copy_mismatch_only():
            mismatch_all=sorted(base_mismatch|gray_mismatch)
            content=f'{tool_name}\n{device}\n不一致画像番号: {", ".join(map(str,mismatch_all))}'
            win.clipboard_clear();win.clipboard_append(content)
        btns=ttk.Frame(main);btns.pack(fill='x',pady=(8,0))
        ttk.Button(btns,text='全画像番号をコピー',command=copy_numbers).pack(side='right')
        ttk.Button(btns,text='不一致画像番号のみコピー',command=copy_mismatch_only).pack(side='right',padx=6)

    def _build_number_cell(self, parent, row, column, numbers, mismatch_numbers, width_chars, limit=22):
        """网格里的一个只读单行小文本框：把不一致的图片号标红，其余保持默认颜色。"""
        box=tk.Text(parent,height=1,width=width_chars,wrap='none',relief='flat',
                    borderwidth=0,highlightthickness=0,font=('Consolas',9))
        box.tag_configure('mismatch',foreground='#c0392b',font=('Consolas',9,'bold'))
        mismatch_set=set(mismatch_numbers)
        shown=numbers[:limit]
        if not shown:
            box.insert('end','-')
        else:
            for idx,n in enumerate(shown):
                if idx:box.insert('end',', ')
                box.insert('end',str(n),('mismatch',) if n in mismatch_set else ())
            if len(numbers)>limit:
                box.insert('end',f' ...(+{len(numbers)-limit})')
        box.configure(state='disabled')
        box.grid(row=row,column=column,sticky='w',padx=2,pady=1)
        return box

    def show_ng_tool_statistics(self):
        if not self.samples:
            messagebox.showwarning('Info','先に比較を実行してください。')
            return
        stats=self.collect_ng_tool_statistics()
        win=tk.Toplevel(self.frame)
        win.title(f'{self.name} NGツール統計・元画像番号')
        win.geometry('1560x760');win.minsize(1000,520)
        top=ttk.Frame(win,padding=8);top.pack(fill='x')
        ttk.Label(
            top,
            text=(f'基本サンプル数： {stats["base_total"]}    GRAY除外後： {stats["nongray_total"]}    '
                  '画像番号は旧CSVの元順序です。欠損挿入、反転、分類順の影響を受けません。\n'
                  '图片号中的红色数字 = 该位置设备1/设备2判定不一致；若本设备该工具本身未报NG，'
                  '红色号码即为对侧设备报NG时镜像过来的本设备对应照片，方便直接核对/修改。双击任意行可查看并复制完整图片号'),
            font=('',10,'bold'),justify='left'
        ).pack(side='left')
        ttk.Button(top,text='CSV出力',command=lambda:self.export_ng_tool_statistics(stats)).pack(side='right')

        nb=ttk.Notebook(win);nb.pack(fill='both',expand=True,padx=8,pady=(0,8))
        col_specs=[
            ('順位',5,'center'),('NGツール',26,'w'),('NGサンプル数',9,'center'),('全サンプル比率',9,'center'),
            ('不一致数',9,'center'),('元画像番号（欠損挿入・反転前）',46,'w'),('GRAY除外後NG数',13,'center'),
            ('GRAY除外後比率',11,'center'),('GRAY除外後不一致数',13,'center'),('GRAY除外後画像番号',46,'w'),
        ]
        for device,base_key,nongray_key in (
            ('装置1','d1_base','d1_nongray'),
            ('装置2','d2_base','d2_nongray'),
        ):
            tab=ttk.Frame(nb);nb.add(tab,text=device)
            wrap=ttk.Frame(tab);wrap.pack(fill='both',expand=True)
            canvas=tk.Canvas(wrap,highlightthickness=0)
            ys=ttk.Scrollbar(wrap,orient='vertical',command=canvas.yview)
            xs=ttk.Scrollbar(wrap,orient='horizontal',command=canvas.xview)
            canvas.configure(yscrollcommand=ys.set,xscrollcommand=xs.set)
            canvas.grid(row=0,column=0,sticky='nsew');ys.grid(row=0,column=1,sticky='ns');xs.grid(row=1,column=0,sticky='ew')
            wrap.rowconfigure(0,weight=1);wrap.columnconfigure(0,weight=1)
            grid=ttk.Frame(canvas)
            canvas.create_window((0,0),window=grid,anchor='nw')
            grid.bind('<Configure>',lambda e,c=canvas:c.configure(scrollregion=c.bbox('all')))

            for c,(label,width,anchor) in enumerate(col_specs):
                ttk.Label(grid,text=label,font=('',9,'bold'),width=width,anchor=anchor).grid(row=0,column=c,sticky='w',padx=2,pady=(2,6))

            base=stats[base_key];nongray=stats[nongray_key]
            rows=[]
            for name in set(base)|set(nongray):
                b=base.get(name,{'count':0,'numbers':[],'mismatch_numbers':[]})
                g=nongray.get(name,{'count':0,'numbers':[],'mismatch_numbers':[]})
                pct=b['count']/stats['base_total']*100 if stats['base_total'] else 0.0
                gpct=g['count']/stats['nongray_total']*100 if stats['nongray_total'] else 0.0
                rows.append((name,b,g,pct,gpct))
            rows.sort(key=lambda row:(-row[3],-row[1]['count'],row[0]))

            for rank,(name,b,g,pct,gpct) in enumerate(rows,1):
                r=rank;widgets=[]
                def add_label(text,idx,row=r):
                    _,width,anchor=col_specs[idx]
                    lab=ttk.Label(grid,text=text,width=width,anchor=anchor)
                    lab.grid(row=row,column=idx,sticky='w',padx=2,pady=1)
                    widgets.append(lab)
                add_label(str(rank),0)
                add_label(name,1)
                add_label(str(b['count']),2)
                add_label(f'{pct:.2f}%',3)
                add_label(str(len(b.get('mismatch_numbers',[]))),4)
                widgets.append(self._build_number_cell(grid,r,5,b['numbers'],b.get('mismatch_numbers',[]),col_specs[5][1]))
                add_label(str(g['count']),6)
                add_label(f'{gpct:.2f}%',7)
                add_label(str(len(g.get('mismatch_numbers',[]))),8)
                widgets.append(self._build_number_cell(grid,r,9,g['numbers'],g.get('mismatch_numbers',[]),col_specs[9][1]))

                def open_detail(event,nm=name,bb=b,gg=g,dv=device):
                    self.show_ng_tool_image_numbers(dv,nm,bb,gg)
                for w in widgets:
                    w.bind('<Double-1>',open_detail)

            ttk.Label(tab,text='任意の行をダブルクリックすると、元画像番号の全件を表示・コピーできます。').pack(anchor='w',pady=4,padx=4)

    def export_ng_tool_statistics(self, stats):
        path=filedialog.asksaveasfilename(
            title='NGツール統計・画像番号の出力',initialfile=f'{self.name}_NG_tool_image_numbers_{time.strftime("%Y%m%d_%H%M%S")}.csv',
            defaultextension='.csv',filetypes=[('CSV','*.csv')]
        )
        if not path:return
        with open(path,'w',encoding='utf-8-sig',newline='') as f:
            writer=csv.writer(f)
            writer.writerow([
                'Group','Device','Rank','NG_Tool','NG_Sample_Count','Total_Samples','Percent',
                'Original_Image_Numbers_No_Blank_No_Reverse','Mismatch_Image_Numbers',
                'NG_Count_Excluding_GRAY','Total_Excluding_GRAY','Percent_Excluding_GRAY',
                'Image_Numbers_Excluding_GRAY','Mismatch_Image_Numbers_Excluding_GRAY'
            ])
            for device,base_key,nongray_key in (
                ('Device1','d1_base','d1_nongray'),('Device2','d2_base','d2_nongray')
            ):
                base=stats[base_key];nongray=stats[nongray_key];rows=[]
                for name in set(base)|set(nongray):
                    b=base.get(name,{'count':0,'numbers':[],'mismatch_numbers':[]})
                    g=nongray.get(name,{'count':0,'numbers':[],'mismatch_numbers':[]})
                    pct=b['count']/stats['base_total']*100 if stats['base_total'] else 0.0
                    gpct=g['count']/stats['nongray_total']*100 if stats['nongray_total'] else 0.0
                    rows.append((name,b,g,pct,gpct))
                rows.sort(key=lambda row:(-row[3],-row[1]['count'],row[0]))
                for rank,(name,b,g,pct,gpct) in enumerate(rows,1):
                    writer.writerow([
                        self.name,device,rank,name,b['count'],stats['base_total'],f'{pct:.4f}',
                        ';'.join(map(str,b['numbers'])),';'.join(map(str,b.get('mismatch_numbers',[]))),
                        g['count'],stats['nongray_total'],
                        f'{gpct:.4f}',';'.join(map(str,g['numbers'])),';'.join(map(str,g.get('mismatch_numbers',[])))
                    ])
        messagebox.showinfo('OK',path)

    def export(self):
        if not self.samples:return
        p=filedialog.asksaveasfilename(initialfile=f'{self.name}_comparison_{time.strftime("%Y%m%d_%H%M%S")}.csv',defaultextension='.csv')
        if p:
            with open(p,'w',encoding='utf-8-sig',newline='') as f:
                w=csv.writer(f);w.writerow(['Group','Position','D1_Result','D2_Result','Match','Manual','Category','Excluded_From_Statistics']);w.writerows([[self.name,s['no'],s['j1'],s['j2'],s['same'],s['manual'],'搬送汚れ' if s.get('transport_dirt') else ('GRAY' if s['manual']=='GRAY' else ''),'YES' if s.get('excluded') else ''] for s in self.samples])

class App(tk.Tk):
    def __init__(self):
        super().__init__();self.title('PLA / PLB 二装置 VISION比較レビュー');self.geometry('1580x960');self.lang=tk.StringVar(value='ja')
        self.device_name_path=Path(__file__).resolve().parent/'PLA_PLB_device_names.json'
        names=self._load_device_names()
        self.device1_name=tk.StringVar(value=names.get('device1','装置1'))
        self.device2_name=tk.StringVar(value=names.get('device2','装置2'))
        self.target_rate_var=tk.StringVar(value=f"{float(names.get('target_rate',0.99))*100:.2f}%")
        self.gray_image_limit=int(names.get('gray_image_limit',5))
        self.dirt_image_limit=int(names.get('dirt_image_limit',5))
        self.ng_tool_image_limit=int(names.get('ng_tool_image_limit',2))
        self.lanes={k:Lane(n) for k,n in [('d1a',self.device1_name.get()+' PLA'),('d1b',self.device1_name.get()+' PLB'),('d2a',self.device2_name.get()+' PLA'),('d2b',self.device2_name.get()+' PLB')]};self.build()
    def _load_device_names(self):
        try:
            if self.device_name_path.is_file():
                data=json.loads(self.device_name_path.read_text(encoding='utf-8-sig'))
                return {'device1':str(data.get('device1','装置1')).strip() or '装置1','device2':str(data.get('device2','装置2')).strip() or '装置2','target_rate':float(data.get('target_rate',0.99)),'gray_image_limit':int(data.get('gray_image_limit',5)),'dirt_image_limit':int(data.get('dirt_image_limit',5)),'ng_tool_image_limit':int(data.get('ng_tool_image_limit',2))}
        except Exception:
            pass
        return {'device1':'装置1','device2':'装置2','target_rate':0.99,'gray_image_limit':5,'dirt_image_limit':5,'ng_tool_image_limit':2}
    def target_rate(self):
        text=self.target_rate_var.get().strip().replace('％','%').replace(',','.')
        if text.endswith('%'):value=float(text[:-1].strip())/100.0
        else:
            value=float(text)
            if value>1:value/=100.0
        if not 0<=value<=1:raise ValueError('目標一致率は0～100%で入力してください。')
        return value
    def _save_common_settings(self):
        name1=self.device1_name.get().strip() or '装置1';name2=self.device2_name.get().strip() or '装置2'
        try:target=self.target_rate()
        except Exception:target=0.99
        self.device_name_path.write_text(json.dumps({'device1':name1,'device2':name2,'target_rate':target,'gray_image_limit':self.gray_image_limit,'dirt_image_limit':self.dirt_image_limit,'ng_tool_image_limit':self.ng_tool_image_limit},ensure_ascii=False,indent=2),encoding='utf-8')
    def save_target_rate(self,event=None):
        try:
            value=self.target_rate();self.target_rate_var.set(f'{value*100:.2f}%');self._save_common_settings()
            if hasattr(self,'target_rate_status'):self.target_rate_status.set('保存済み')
        except Exception as exc:
            if hasattr(self,'target_rate_status'):self.target_rate_status.set('入力エラー')
            messagebox.showerror('目標一致率',str(exc))
    def show_image_output_settings(self):
        win=tk.Toplevel(self);win.title('レポート画像出力設定');win.geometry('520x300');win.resizable(False,False);win.transient(self)
        main=ttk.Frame(win,padding=18);main.pack(fill='both',expand=True)
        ttk.Label(main,text='レポートに表示する画像グループ数',font=('',13,'bold')).grid(row=0,column=0,columnspan=3,sticky='w',pady=(0,12))
        ttk.Label(main,text='1グループ = 2装置 × 各4枚 = 8枚。実データが設定数未満の場合は、存在する最大数だけ出力します。',wraplength=470,justify='left').grid(row=1,column=0,columnspan=3,sticky='w',pady=(0,14))
        gray_var=tk.StringVar(value=str(self.gray_image_limit));dirt_var=tk.StringVar(value=str(self.dirt_image_limit));ng_var=tk.StringVar(value=str(self.ng_tool_image_limit))
        rows=[('GRAY 展示グループ数',gray_var,'分類全体の上限'),('搬送汚れ 展示グループ数',dirt_var,'分類全体の上限'),('NGツール 各ツール展示グループ数',ng_var,'工具ごとの上限')]
        for r,(label,var,note) in enumerate(rows,2):
            ttk.Label(main,text=label).grid(row=r,column=0,sticky='w',pady=7)
            ttk.Spinbox(main,from_=0,to=100,textvariable=var,width=8).grid(row=r,column=1,padx=8)
            ttk.Label(main,text=note,foreground='#666666').grid(row=r,column=2,sticky='w')
        ttk.Label(main,text='0を設定すると、その画像シートには画像を出力しません。統計値は残ります。',foreground='#666666').grid(row=5,column=0,columnspan=3,sticky='w',pady=(10,6))
        def save():
            try:
                values=[int(gray_var.get()),int(dirt_var.get()),int(ng_var.get())]
                if any(v<0 or v>100 for v in values):raise ValueError('0～100の整数で入力してください。')
                self.gray_image_limit,self.dirt_image_limit,self.ng_tool_image_limit=values
                self._save_common_settings();win.destroy()
                messagebox.showinfo('保存完了',f'画像出力設定を保存しました。\nGRAY: {values[0]}組\n搬送汚れ: {values[1]}組\nNGツール: 各工具 {values[2]}組')
            except Exception as exc:messagebox.showerror('入力エラー',str(exc),parent=win)
        buttons=ttk.Frame(main);buttons.grid(row=6,column=0,columnspan=3,sticky='e',pady=(12,0))
        ttk.Button(buttons,text='キャンセル',command=win.destroy).pack(side='right')
        ttk.Button(buttons,text='保存',command=save).pack(side='right',padx=8)

    def save_device_names(self,event=None):
        name1=self.device1_name.get().strip() or '装置1';name2=self.device2_name.get().strip() or '装置2'
        self.device1_name.set(name1);self.device2_name.set(name2)
        self._save_common_settings()
        for key,suffix in (('d1a','PLA'),('d1b','PLB')):self.lanes[key].name=f'{name1} {suffix}'
        for key,suffix in (('d2a','PLA'),('d2b','PLB')):self.lanes[key].name=f'{name2} {suffix}'
        if hasattr(self,'nb'):
            for key in ('d1a','d1b','d2a','d2b'):
                self.nb.tab(self.tabs[key],text=self.lanes[key].name);self.editors[key].input.configure(text=self.lanes[key].name)
        if hasattr(self,'device_name_status'):self.device_name_status.set('保存済み')
    def device_name(self,index):
        return self.device1_name.get().strip() if index==1 else self.device2_name.get().strip()
    def t(self,k):return TXT[self.lang.get()][k]
    def build(self):
        top=ttk.Frame(self,padding=5);top.pack(fill='x');self.langlab=ttk.Label(top,text='表示言語：日本語');self.langlab.pack(side='left')
        names_bar=ttk.Frame(top);names_bar.pack(side='left',padx=18)
        ttk.Label(names_bar,text='装置名1：').pack(side='left')
        e1=ttk.Entry(names_bar,textvariable=self.device1_name,width=18);e1.pack(side='left',padx=(0,8))
        ttk.Label(names_bar,text='装置名2：').pack(side='left')
        e2=ttk.Entry(names_bar,textvariable=self.device2_name,width=18);e2.pack(side='left',padx=(0,6))
        self.device_name_status=tk.StringVar(value='保存済み');ttk.Label(names_bar,textvariable=self.device_name_status,foreground='#666666').pack(side='left')
        ttk.Label(names_bar,text='  目標一致率：').pack(side='left',padx=(12,0))
        target_entry=ttk.Entry(names_bar,textvariable=self.target_rate_var,width=10);target_entry.pack(side='left')
        self.target_rate_status=tk.StringVar(value='保存済み');ttk.Label(names_bar,textvariable=self.target_rate_status,foreground='#666666').pack(side='left',padx=(4,0))
        for entry in (e1,e2):
            entry.bind('<Return>',self.save_device_names);entry.bind('<FocusOut>',self.save_device_names);entry.bind('<Key>',lambda event:self.device_name_status.set('未保存'))
        target_entry.bind('<Return>',self.save_target_rate);target_entry.bind('<FocusOut>',self.save_target_rate);target_entry.bind('<Key>',lambda event:self.target_rate_status.set('未保存'))
        ttk.Button(names_bar,text='画像出力設定',command=self.show_image_output_settings).pack(side='left',padx=(12,0))
        ttk.Button(names_bar,text='CSV・対応画像ZIP',command=self.open_csv_image_zip_dialog).pack(side='left',padx=(8,0))
        ttk.Button(names_bar,text='全選択バックアップ',command=self.save_all_selection_backup).pack(side='left',padx=(8,0))
        ttk.Button(names_bar,text='全選択を復元',command=self.load_all_selection_backup).pack(side='left',padx=(4,0))
        self.allbtn=ttk.Button(top,text=self.t('all_export'),command=self.export_all);self.allbtn.pack(side='right')
        self.loadcfgbtn=ttk.Button(top,text='基準設定読込',command=self.load_base_config);self.loadcfgbtn.pack(side='right',padx=4)
        self.savecfgbtn=ttk.Button(top,text='基準設定保存',command=self.save_base_config);self.savecfgbtn.pack(side='right',padx=4)
        self.loadcfgbtn=ttk.Button(top,text='位置設定読込',command=self.load_position_config);self.loadcfgbtn.pack(side='right',padx=4)
        self.savecfgbtn=ttk.Button(top,text='位置設定保存',command=self.save_position_config);self.savecfgbtn.pack(side='right',padx=4)
        self.nb=ttk.Notebook(self);self.nb.pack(fill='both',expand=True);self.tabs={};self.editors={}
        self._loaded_pages=set();self._loading_pages=set();self.ra=None;self.rb=None
        self.sumvar=tk.StringVar(value='A側（PLA） 未読込 | B側（PLB） 未読込')
        pages=[('d1a',self.lanes['d1a'].name),('d1b',self.lanes['d1b'].name),('d2a',self.lanes['d2a'].name),('d2b',self.lanes['d2b'].name),('ra','PLA '+self.t('review')),('rb','PLB '+self.t('review')),('sum',self.t('summary'))]
        for key,title in pages:
            tab=ttk.Frame(self.nb);self.tabs[key]=tab;self.nb.add(tab,text=title)
            ttk.Label(tab,text=f'{title}\n\n初回選択時に読み込みます',font=('',15,'bold'),foreground='#666666',justify='center').place(relx=.5,rely=.44,anchor='center')
        self.nb.bind('<<NotebookTabChanged>>',self._on_lazy_tab_changed)
        self.after(100,lambda:self._ensure_page('d1a'))
        self.relabel()
    def _selected_page_key(self):
        selected=str(self.nb.select())
        return next((key for key,tab in self.tabs.items() if str(tab)==selected),None)
    def _on_lazy_tab_changed(self,event=None):
        key=self._selected_page_key()
        if key:self._ensure_page(key)
    def _loading_view(self,key):
        tab=self.tabs[key]
        for child in tab.winfo_children():child.destroy()
        ttk.Label(tab,text='ページを読み込み中...',font=('',14,'bold')).place(relx=.5,rely=.43,anchor='center')
        bar=ttk.Progressbar(tab,mode='indeterminate',length=380);bar.place(relx=.5,rely=.5,anchor='center');bar.start(12)
    def _ensure_page(self,key):
        if key in self._loaded_pages or key in self._loading_pages:return
        self._loading_pages.add(key);self._loading_view(key);self.after(35,lambda:self._build_lazy_page(key))
    def _build_lazy_page(self,key):
        tab=self.tabs[key]
        try:
            dependencies={'ra':('d1a','d2a'),'rb':('d1b','d2b')}.get(key,())
            missing=[x for x in dependencies if x not in self._loaded_pages]
            if missing:
                for dep in missing:self._ensure_page(dep)
                self.after(80,lambda:self._build_lazy_page(key));return
            for child in tab.winfo_children():child.destroy()
            if key in ('d1a','d1b','d2a','d2b'):
                self.editors[key]=Editor(tab,self.lanes[key],self)
            elif key=='ra':self.ra=Review(tab,'PLA',self.lanes['d1a'],self.lanes['d2a'],self)
            elif key=='rb':self.rb=Review(tab,'PLB',self.lanes['d1b'],self.lanes['d2b'],self)
            elif key=='sum':
                panel=ttk.Frame(tab,padding=30);panel.pack(fill='both',expand=True)
                ttk.Label(panel,text='機差評価 総合統計',font=('',22,'bold')).pack(pady=(70,18))
                ttk.Label(panel,textvariable=self.sumvar,font=('',24,'bold')).pack(pady=12)
                ttk.Label(panel,text='PLA・PLBの比較結果を1つのExcelファイルにまとめて出力します。',font=('',11)).pack(pady=(20,8))
                ttk.Button(panel,text='PLA・PLB統合レポートを出力',command=self.export_full_combined_report,width=34).pack(ipady=10,pady=8)
                ttk.Button(panel,text='PLA・PLB統合PPTを出力',command=self.export_combined_ppt,width=34).pack(ipady=10,pady=8)
            self._loaded_pages.add(key);self._loading_pages.discard(key);self.relabel();self.summary()
        except Exception as exc:
            self._loading_pages.discard(key)
            for child in tab.winfo_children():child.destroy()
            ttk.Label(tab,text=f'ページ読込エラー\n\n{type(exc).__name__}: {exc}',foreground='#C00000',justify='center').place(relx=.5,rely=.45,anchor='center')
    def _ensure_all_editors(self):
        for key in ('d1a','d1b','d2a','d2b'):self._ensure_page(key)
        return all(key in self._loaded_pages for key in ('d1a','d1b','d2a','d2b'))
    def relabel(self):
        self.langlab.configure(text='表示言語：日本語');self.allbtn.configure(text=self.t('all_export'))
        for e in self.editors.values():
            e.relabel()
            if e.lane.items:e.refresh()
        if self.ra is not None:self.ra.relabel()
        if self.rb is not None:self.rb.relabel()
        self.nb.tab(self.tabs['ra'],text='PLA '+self.t('review'));self.nb.tab(self.tabs['rb'],text='PLB '+self.t('review'));self.nb.tab(self.tabs['sum'],text=self.t('summary'))
    def changed(self):
        if self.ra is not None:self.ra.clear()
        if self.rb is not None:self.rb.clear()
    def summary(self):
        if not hasattr(self,'sumvar'):return
        if self.ra is None or self.rb is None:
            self.sumvar.set('A側（PLA） 未読込 | B側（PLB） 未読込');return
        a,b=self.ra.stats,self.rb.stats
        ar=a['gray_same']/a['gray_valid']*100 if a['gray_valid'] else 0
        br=b['gray_same']/b['gray_valid']*100 if b['gray_valid'] else 0
        a_raw=sum(1 for x in self.ra.samples if x.get('valid'))
        b_raw=sum(1 for x in self.rb.samples if x.get('valid'))
        self.sumvar.set(
            f'A側（PLA） 排除前 {a_raw}件 / 最終 {a.get("gray_valid",0)}件 / 一致率 {ar:.2f}%'
            f'  |  B側（PLB） 排除前 {b_raw}件 / 最終 {b.get("gray_valid",0)}件 / 一致率 {br:.2f}%'
        )
    def export_combined_ppt(self):
        """PLA・PLB統合結果を日本語PowerPointとして出力する。"""
        if not self.ra.samples or not self.rb.samples:
            messagebox.showwarning('確認','PLAとPLBの両方で先に「比較実行」を行ってください。')
            return
        # python-pptxが未導入なら、このプログラムが使用中のPythonへ自動導入する。
        # VS Codeのターミナルと実行中Pythonが異なる場合でも sys.executable を使うため確実。
        try:
            from pptx import Presentation
            from pptx.util import Inches, Pt
            from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
            from pptx.enum.shapes import MSO_SHAPE
            from pptx.dml.color import RGBColor
        except ImportError:
            install = messagebox.askyesno(
                'PPT出力ライブラリ',
                'PowerPoint出力用の python-pptx がまだ導入されていません。\n\n'
                '今すぐ自動インストールしますか？\n'
                f'使用中のPython：\n{sys.executable}'
            )
            if not install:
                return
            install_win=tk.Toplevel(self);install_win.title('python-pptx インストール');install_win.geometry('560x145');install_win.resizable(False,False)
            ttk.Label(install_win,text='python-pptxをインストールしています。しばらくお待ちください。',font=('',10,'bold')).pack(pady=(20,8))
            install_bar=ttk.Progressbar(install_win,mode='indeterminate',length=480);install_bar.pack(pady=5);install_bar.start(10)
            install_win.update()
            try:
                result=subprocess.run(
                    [sys.executable,'-m','pip','install','--upgrade','python-pptx'],
                    capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=300
                )
                install_bar.stop();install_win.destroy()
                if result.returncode != 0:
                    detail=(result.stderr or result.stdout or '不明なエラー')[-1800:]
                    messagebox.showerror(
                        'インストール失敗',
                        'python-pptxを自動インストールできませんでした。\n\n'
                        f'使用中のPython：{sys.executable}\n\n{detail}'
                    )
                    return
                importlib.invalidate_caches()
                from pptx import Presentation
                from pptx.util import Inches, Pt
                from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
                from pptx.enum.shapes import MSO_SHAPE
                from pptx.dml.color import RGBColor
                messagebox.showinfo('インストール完了','python-pptxを導入しました。続けてPPTを出力します。')
            except Exception as exc:
                try:install_bar.stop();install_win.destroy()
                except Exception:pass
                messagebox.showerror(
                    'インストール失敗',
                    f'python-pptxの導入中にエラーが発生しました。\n\n{type(exc).__name__}: {exc}\n\n'
                    f'使用中のPython：{sys.executable}'
                )
                return
        stamp=time.strftime('%Y%m%d_%H%M%S')
        path=filedialog.asksaveasfilename(
            title='PLA・PLB統合PPTを保存',
            initialfile=f'PLA_PLB統合検査レポート_{stamp}.pptx',
            defaultextension='.pptx',filetypes=[('PowerPoint','*.pptx')]
        )
        if not path:return
        win=tk.Toplevel(self);win.title('PPT出力');win.geometry('540x150');win.resizable(False,False)
        ttk.Label(win,text='PLA・PLB統合PPTを作成しています。',font=('',10,'bold')).pack(pady=(18,8))
        pv=tk.DoubleVar(value=0);ttk.Progressbar(win,maximum=100,variable=pv,length=470).pack(pady=4)
        status=tk.StringVar(value='準備中...');ttk.Label(win,textvariable=status).pack(pady=5)

        def worker():
            temp_files=[]
            try:
                prs=Presentation();prs.slide_width=Inches(13.333);prs.slide_height=Inches(7.5)
                blank=prs.slide_layouts[6]
                navy=RGBColor(23,54,93);blue=RGBColor(47,117,181);white=RGBColor(255,255,255)
                light_blue=RGBColor(221,235,247);light_green=RGBColor(226,240,217)
                orange=RGBColor(198,89,17);gray=RGBColor(127,140,141);red=RGBColor(192,0,0)
                green=RGBColor(84,130,53)
                device1=self.device_name(1);device2=self.device_name(2);target=self.target_rate()
                def progress(v,t):self.after(0,lambda:(pv.set(v),status.set(t)))
                def add_rect(slide,x,y,w,h,fill,line=None,radius=False):
                    shape=slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE,Inches(x),Inches(y),Inches(w),Inches(h))
                    shape.fill.solid();shape.fill.fore_color.rgb=fill
                    shape.line.color.rgb=line or fill
                    return shape
                def add_text(slide,text,x,y,w,h,size=18,bold=False,color=RGBColor(31,31,31),align=PP_ALIGN.LEFT,fill=None):
                    if fill is not None:
                        add_rect(slide,x,y,w,h,fill)
                    box=slide.shapes.add_textbox(Inches(x),Inches(y),Inches(w),Inches(h))
                    tf=box.text_frame;tf.clear();tf.word_wrap=True;tf.vertical_anchor=MSO_ANCHOR.MIDDLE
                    p=tf.paragraphs[0];p.text=str(text);p.alignment=align
                    p.font.name='Yu Gothic';p.font.size=Pt(size);p.font.bold=bold;p.font.color.rgb=color
                    return box
                def title(slide,text,sub=''):
                    add_rect(slide,0,0,13.333,0.72,navy)
                    add_text(slide,text,0.35,0.07,12.6,0.48,24,True,white,PP_ALIGN.LEFT)
                    if sub:add_text(slide,sub,0.38,0.77,12.3,0.35,10,False,RGBColor(90,90,90))
                def add_image_contain(slide,path,x,y,w,h):
                    if not path or not os.path.isfile(path):
                        add_text(slide,'画像なし',x,y,w,h,12,False,RGBColor(100,100,100),PP_ALIGN.CENTER,RGBColor(245,245,245));return
                    try:
                        from PIL import Image as PILImage
                        with PILImage.open(path) as im:
                            iw,ih=im.size
                        scale=min(w/iw,h/ih);pw=iw*scale;ph=ih*scale
                        slide.shapes.add_picture(path,Inches(x+(w-pw)/2),Inches(y+(h-ph)/2),Inches(pw),Inches(ph))
                    except Exception:
                        add_text(slide,'画像読込失敗',x,y,w,h,11,False,red,PP_ALIGN.CENTER,RGBColor(252,228,214))
                def stats(review):
                    st=review.stats
                    raw_valid=sum(1 for sm in review.samples if sm.get('valid'))
                    valid=st.get('gray_valid',0);same=st.get('gray_same',0)
                    return raw_valid,valid,same,valid-same,(same/valid if valid else 0),st.get('gray_count',0),st.get('excluded',0)

                # 1. Cover
                slide=prs.slides.add_slide(blank);add_rect(slide,0,0,13.333,7.5,navy)
                add_text(slide,'PLA・PLB 統合検査レポート',0.65,1.55,12,0.9,30,True,white,PP_ALIGN.CENTER)
                add_text(slide,f'{device1} vs {device2}',0.65,2.58,12,0.55,22,True,RGBColor(190,220,245),PP_ALIGN.CENTER)
                add_text(slide,f'出力日時：{time.strftime("%Y/%m/%d %H:%M:%S")}',0.65,5.65,12,0.35,12,False,white,PP_ALIGN.CENTER)
                progress(8,'表紙を作成しました')

                # 2. Summary
                slide=prs.slides.add_slide(blank);title(slide,'集計サマリー',f'{device1} vs {device2}  |  目標一致率 {target:.2%}')
                rows=[]
                for name,review in (('PLA',self.ra),('PLB',self.rb)):
                    raw,v,s,d,r,g,e=stats(review);rows.append((name,raw,v,s,d,r,g,e))
                cards=[('A側（PLA）一致率',f'{rows[0][5]:.2%}',light_green),('B側（PLB）一致率',f'{rows[1][5]:.2%}',light_blue),('A側目標判定','達成' if rows[0][5]>=target else '未達',RGBColor(226,239,218) if rows[0][5]>=target else RGBColor(244,204,204)),('B側目標判定','達成' if rows[1][5]>=target else '未達',RGBColor(226,239,218) if rows[1][5]>=target else RGBColor(244,204,204))]
                for i,(lab,val,color) in enumerate(cards):
                    x=0.45+i*3.18;add_rect(slide,x,1.25,2.85,1.22,color,navy,True);add_text(slide,lab,x+0.15,1.36,2.55,0.3,13,True,navy,PP_ALIGN.CENTER);add_text(slide,val,x+0.15,1.72,2.55,0.55,24,True,green if ('率' in lab and float(val.strip('%'))>=target*100) or val=='達成' else red if val=='未達' else navy,PP_ALIGN.CENTER)
                heads=['区分','排除前総数','最終対象','一致','不一致','一致率','GRAY','搬送汚れ']
                widths=[1.45,1.35,1.25,1.1,1.1,1.25,1.15,1.35];x0=0.72;y0=3.05
                x=x0
                for h,w in zip(heads,widths):add_text(slide,h,x,y0,w,0.48,12,True,white,PP_ALIGN.CENTER,blue);x+=w
                rows[0]=('A側（PLA）',)+rows[0][1:]
                rows[1]=('B側（PLB）',)+rows[1][1:]
                for ri,row in enumerate(rows):
                    x=x0;y=y0+0.48+ri*0.58;fill=light_green if ri==0 else light_blue
                    vals=[row[0],row[1],row[2],row[3],row[4],f'{row[5]:.2%}',row[6],row[7]]
                    for v,w in zip(vals,widths):add_text(slide,v,x,y,w,0.54,12,True,RGBColor(31,31,31),PP_ALIGN.CENTER,fill);x+=w
                progress(18,'集計サマリーを作成しました')

                # A側（PLA）・B側（PLB）を完全に分離して工具占比を分析する。
                def side_tools(items):
                    counts={}
                    for sm in items:
                        names=set()
                        for side in ('x','y'):
                            item=sm.get(side)
                            if item:names.update(str(v).strip() for v in (item.get('new',{}).get('tools',[]) or []) if str(v).strip())
                        for name in names:
                            if not is_aggregate_judgement_tool(name):counts[name]=counts.get(name,0)+1
                    return sorted(counts.items(),key=lambda kv:(-kv[1],kv[0]))
                for side_label,review,side_fill in (('A側（PLA）',self.ra,light_green),('B側（PLB）',self.rb,light_blue)):
                    gray_items=[sm for sm in review.samples if sm.get('valid') and sm.get('manual')=='GRAY']
                    dirt_items=[sm for sm in review.samples if sm.get('valid') and (sm.get('transport_dirt') or sm.get('manual')=='搬送汚れ')]
                    slide=prs.slides.add_slide(blank);title(slide,f'{side_label} GRAY・搬送汚れ エラーツール占比分析','A側とB側を混合せず個別集計')
                    for ci,(label,items,color) in enumerate((('GRAY',gray_items,gray),('搬送汚れ',dirt_items,orange))):
                        x=0.42+ci*6.48;add_text(slide,f'{label}  対象数：{len(items)}件',x,1.1,6.08,0.48,15,True,white,PP_ALIGN.LEFT,color)
                        ranked=side_tools(items)[:8]
                        for ri,(tool,count) in enumerate(ranked):
                            y=1.72+ri*0.61;pct=count/len(items) if items else 0
                            add_text(slide,str(ri+1),x,y,0.38,0.52,10,True,navy,PP_ALIGN.CENTER,side_fill)
                            add_text(slide,tool,x+0.42,y,4.22,0.52,9,ri<3,RGBColor(31,31,31),PP_ALIGN.LEFT,RGBColor(255,255,255))
                            add_text(slide,f'{count}件\n{pct:.1%}',x+4.68,y,1.4,0.52,10,True,color,PP_ALIGN.CENTER,RGBColor(248,248,248))
                        if not ranked:add_text(slide,'該当ツールなし',x,2.0,6.08,0.7,14,False,RGBColor(100,100,100),PP_ALIGN.CENTER,RGBColor(245,245,245))
                progress(28,'A側・B側の工具占比分析を作成しました')

                # NG tool image slides, up to configured groups per tool
                candidate={}
                for group,review in (('A側',self.ra),('B側',self.rb)):
                    for sm in review.samples:
                        if not sm.get('valid') or sm.get('excluded'):continue
                        names=set()
                        for side in ('x','y'):
                            item=sm.get(side)
                            if item:names.update(item.get('new',{}).get('tools',[]) or [])
                        for tool in names:
                            if tool and not is_aggregate_judgement_tool(tool):candidate.setdefault(tool,[]).append((group,sm))
                selected_tools=sorted(candidate.items(),key=lambda kv:(-len(kv[1]),kv[0]))
                total_groups=sum(min(self.ng_tool_image_limit,len(v)) for _,v in selected_tools)
                done=0
                for tool,entries in selected_tools:
                    for group,sm in entries[:self.ng_tool_image_limit]:
                        slide=prs.slides.add_slide(blank);title(slide,'NGツール画像対照',f'対象：{tool}  |  {group} 位置 {sm.get("no")}  |  {device1}={sm.get("j1","")} / {device2}={sm.get("j2","")}')
                        for di,(label,item,fill) in enumerate(((device1,sm.get('x'),light_blue),(device2,sm.get('y'),light_green))):
                            y=1.22+di*3.0;add_text(slide,label,0.35,y,1.15,0.36,12,True,navy,PP_ALIGN.CENTER,fill)
                            pics=(item.get('pics') or {}) if item else {};rec=item.get('new',{}) if item else {};per=rec.get('image_tools',{}) or {};common=rec.get('common_tools',[]) or []
                            for no in range(1,5):
                                x=1.58+(no-1)*2.9;specific=list(per.get(no,[]) or []);parts=[]
                                if specific:parts.append('NG: '+', '.join(specific))
                                if common:parts.append('共通NG: '+', '.join(common))
                                tool_text=' / '.join(parts) if parts else 'NGなし';hit=tool in specific or tool in common
                                add_text(slide,f'画像{no}  {tool_text}',x,y,2.72,0.42,8,True,red if hit else RGBColor(80,80,80),PP_ALIGN.LEFT,RGBColor(244,204,204) if hit else fill)
                                add_image_contain(slide,pics.get(no),x,y+0.45,2.72,2.25)
                        done+=1;progress(28+int(52*done/max(1,total_groups)),f'NGツール画像を作成中：{done}/{total_groups}')

                # Separate GRAY and transport dirt photo slides
                def category_slides(group,category,items,limit,color):
                    for sm in items[:limit]:
                        slide=prs.slides.add_slide(blank);title(slide,f'{group} {category} 画像対照',f'位置 {sm.get("no")}  |  {device1}={sm.get("j1","")} / {device2}={sm.get("j2","")}')
                        for di,(label,item,fill) in enumerate(((device1,sm.get('x'),light_blue),(device2,sm.get('y'),light_green))):
                            y=1.22+di*3.0;add_text(slide,label,0.35,y,1.15,0.36,12,True,navy,PP_ALIGN.CENTER,fill)
                            pics=(item.get('pics') or {}) if item else {};rec=item.get('new',{}) if item else {};per=rec.get('image_tools',{}) or {};common=rec.get('common_tools',[]) or []
                            for no in range(1,5):
                                x=1.58+(no-1)*2.9;specific=list(per.get(no,[]) or []);parts=[]
                                if specific:parts.append('NG: '+', '.join(specific))
                                if common:parts.append('共通NG: '+', '.join(common))
                                add_text(slide,f'画像{no}  '+(' / '.join(parts) if parts else 'NGなし'),x,y,2.72,0.42,8,True,red if parts else RGBColor(80,80,80),PP_ALIGN.LEFT,RGBColor(252,228,214) if parts else fill)
                                add_image_contain(slide,pics.get(no),x,y+0.45,2.72,2.25)
                category_slides('A側','GRAY',[sm for sm in self.ra.samples if sm.get('manual')=='GRAY'],self.gray_image_limit,gray)
                category_slides('B側','GRAY',[sm for sm in self.rb.samples if sm.get('manual')=='GRAY'],self.gray_image_limit,gray)
                category_slides('A側','搬送汚れ',[sm for sm in self.ra.samples if sm.get('transport_dirt') or sm.get('manual')=='搬送汚れ'],self.dirt_image_limit,orange)
                category_slides('B側','搬送汚れ',[sm for sm in self.rb.samples if sm.get('transport_dirt') or sm.get('manual')=='搬送汚れ'],self.dirt_image_limit,orange)
                progress(94,'PPTを保存しています')
                prs.save(path);progress(100,'完了')
                self.after(0,lambda:(win.destroy(),messagebox.showinfo('出力完了',f'PLA・PLB統合PPTを保存しました。\n{path}')))
            except Exception as exc:
                self.after(0,lambda e=exc:(win.destroy(),messagebox.showerror('PPT出力エラー',f'{type(e).__name__}: {e}')))
        threading.Thread(target=worker,daemon=True).start()

    def export_full_combined_report(self):
        """PLA・PLBの統計、明細、分類別画像を1つのExcelブックへ統合する。"""
        if not self.ra.samples or not self.rb.samples:
            messagebox.showwarning('確認','PLAとPLBの両方で先に「比較実行」を行ってください。')
            return
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font,PatternFill,Alignment,Border,Side
            from openpyxl.drawing.image import Image as XLImage
            from openpyxl.utils import get_column_letter
        except ImportError:
            messagebox.showerror('エラー','Excel出力には openpyxl が必要です。\npip install openpyxl')
            return
        stamp=time.strftime('%Y%m%d_%H%M%S')
        path=filedialog.asksaveasfilename(
            title='PLA・PLB統合レポートを保存',
            initialfile=f'PLA_PLB統合検査レポート_{stamp}.xlsx',
            defaultextension='.xlsx',filetypes=[('Excel','*.xlsx')]
        )
        if not path:return
        win=tk.Toplevel(self);win.title('PLA・PLB統合レポート出力');win.geometry('540x150');win.resizable(False,False)
        ttk.Label(win,text='PLA・PLBの統合レポートを作成しています。',font=('',10,'bold')).pack(pady=(18,8))
        pv=tk.DoubleVar(value=0);ttk.Progressbar(win,maximum=100,variable=pv,length=470).pack(pady=4)
        status=tk.StringVar(value='準備中...');ttk.Label(win,textvariable=status).pack(pady=5)
        def worker():
            try:
                wb=Workbook();overview=wb.active;overview.title='集計サマリー'
                navy='17365D';blue='2F75B5';white='FFFFFF';green='548235';red='C00000'
                soft_blue='DDEBF7';soft_green='E2F0D9';soft_gray='F3F6F9';soft_orange='FFF2CC';line='D9E2F3'
                thin=Side(style='thin',color=line);device1=self.device_name(1);device2=self.device_name(2);target=self.target_rate()
                def progress(v,t):self.after(0,lambda:(pv.set(v),status.set(t)))
                overview.sheet_view.showGridLines=False;overview.merge_cells('A1:J2')
                overview['A1']=f'PLA・PLB 統合検査レポート  {device1} vs {device2}'
                overview['A1'].font=Font(size=21,bold=True,color=white);overview['A1'].fill=PatternFill('solid',fgColor=navy);overview['A1'].alignment=Alignment(horizontal='center',vertical='center')
                overview.merge_cells('A3:J3');overview['A3']=f'出力日時：{time.strftime("%Y/%m/%d %H:%M:%S")}';overview['A3'].alignment=Alignment(horizontal='right')
                headers=['区分','排除前総数','最終対象数','一致数','不一致数','一致率','GRAY数','搬送汚れ数','目標一致率','判定']
                for c,h in enumerate(headers,1):
                    cell=overview.cell(5,c,h);cell.font=Font(bold=True,color=white);cell.fill=PatternFill('solid',fgColor=blue);cell.alignment=Alignment(horizontal='center')
                for r,(name,review,fill) in enumerate((('A側（PLA）',self.ra,soft_green),('B側（PLB）',self.rb,soft_blue)),6):
                    st=review.stats
                    raw_valid=sum(1 for sm in review.samples if sm.get('valid'))
                    valid=st.get('gray_valid',0);same=st.get('gray_same',0);gray=st.get('gray_count',0);dirt=st.get('excluded',0);rate=same/valid if valid else 0
                    vals=[name,raw_valid,valid,same,valid-same,rate,gray,dirt,target,'達成' if rate>=target else '未達']
                    for c,v in enumerate(vals,1):overview.cell(r,c,v).fill=PatternFill('solid',fgColor=fill);overview.cell(r,c).border=Border(bottom=thin);overview.cell(r,c).alignment=Alignment(horizontal='center')
                    overview.cell(r,6).number_format='0.00%';overview.cell(r,9).number_format='0.00%'
                for col,w in {'A':18,'B':14,'C':14,'D':12,'E':12,'F':13,'G':12,'H':15,'I':14,'J':12}.items():overview.column_dimensions[col].width=w
                overview.freeze_panes='A5';progress(12,'総合集計を作成しました')

                def add_detail(group,review):
                    ws=wb.create_sheet(f'{group}検査結果');ws.sheet_view.showGridLines=False
                    ws.merge_cells('A1:N2');ws['A1']=f'{group} 検査結果  {device1} vs {device2}';ws['A1'].font=Font(size=17,bold=True,color=white);ws['A1'].fill=PatternFill('solid',fgColor=navy);ws['A1'].alignment=Alignment(horizontal='center')
                    hs=['位置','行','列',f'{device1}画像時刻',f'{device1}判定',f'{device2}画像時刻',f'{device2}判定','人判定','一致','分類','統計除外',f'{device1} NGツール',f'{device2} NGツール','備考']
                    for c,h in enumerate(hs,1):ws.cell(4,c,h).font=Font(bold=True,color=white);ws.cell(4,c).fill=PatternFill('solid',fgColor=blue)
                    for r,sm in enumerate(review.samples,5):
                        x,y=sm.get('x'),sm.get('y');cat='搬送汚れ' if sm.get('transport_dirt') else ('GRAY' if sm.get('manual')=='GRAY' else ('不一致' if sm.get('valid') and not sm.get('same') else ''))
                        vals=[sm.get('no'),(sm.get('no',1)-1)//20+1,pallet_physical_column(sm.get('no',1)),x['old']['ts'] if x else '',sm.get('j1',''),y['old']['ts'] if y else '',sm.get('j2',''),sm.get('manual',''),'○' if sm.get('same') else '',cat,'対象外' if sm.get('excluded') else '',', '.join(x['new']['tools']) if x else '',', '.join(y['new']['tools']) if y else '',sm.get('auto_gray_reason','')]
                        row_fill=soft_gray if r%2 else 'FFFFFF'
                        for c,v in enumerate(vals,1):ws.cell(r,c,v);ws.cell(r,c).fill=PatternFill('solid',fgColor=row_fill);ws.cell(r,c).alignment=Alignment(vertical='center',wrap_text=c in (12,13,14))
                        if cat=='GRAY':
                            for c in range(1,15):ws.cell(r,c).fill=PatternFill('solid',fgColor='E7E6E6')
                        elif cat=='搬送汚れ':
                            for c in range(1,15):ws.cell(r,c).fill=PatternFill('solid',fgColor=soft_orange)
                    for c,w in enumerate([9,7,7,23,11,23,11,12,8,14,10,38,38,20],1):ws.column_dimensions[get_column_letter(c)].width=w
                    ws.freeze_panes='A5';ws.auto_filter.ref=f'A4:N{len(review.samples)+4}'
                progress(28,'集計サマリーを作成しました')

                cs=wb.create_sheet('A側・B側工具分析');cs.sheet_view.showGridLines=False
                cs.merge_cells('A1:F2');cs['A1']='A側・B側 GRAY・搬送汚れ エラーツール占比分析'
                cs['A1'].font=Font(size=17,bold=True,color=white);cs['A1'].fill=PatternFill('solid',fgColor=navy);cs['A1'].alignment=Alignment(horizontal='center')
                def side_merged_tools(items):
                    counts={};positions={}
                    for sm in items:
                        names=set()
                        for side in ('x','y'):
                            item=sm.get(side)
                            if item:names.update(str(x).strip() for x in (item.get('new',{}).get('tools',[]) or []) if str(x).strip())
                        for name in names:
                            if is_aggregate_judgement_tool(name):continue
                            counts[name]=counts.get(name,0)+1;positions.setdefault(name,[]).append(sm.get('no'))
                    return sorted(((n,c,positions[n]) for n,c in counts.items()),key=lambda x:(-x[1],x[0]))
                def write_side_category(start,side_label,title,items,fill):
                    cs.merge_cells(start_row=start,start_column=1,end_row=start,end_column=6)
                    cs.cell(start,1,f'{side_label}  {title}  対象数：{len(items)}件');cs.cell(start,1).font=Font(bold=True,color=white);cs.cell(start,1).fill=PatternFill('solid',fgColor=fill)
                    hs=['順位','エラーツール','該当数','分類対象数','分類内占比','該当位置']
                    for c,h in enumerate(hs,1):cs.cell(start+1,c,h);cs.cell(start+1,c).font=Font(bold=True);cs.cell(start+1,c).fill=PatternFill('solid',fgColor='D9E2F3')
                    row=start+2
                    for rank,(tool,count,pos) in enumerate(side_merged_tools(items),1):
                        vals=[rank,tool,count,len(items),count/len(items) if items else 0,';'.join(map(str,pos))]
                        for c,v in enumerate(vals,1):cs.cell(row,c,v);cs.cell(row,c).alignment=Alignment(vertical='center',wrap_text=c in (2,6))
                        cs.cell(row,5).number_format='0.0%';row+=1
                    if row==start+2:cs.cell(row,2,'該当ツールなし');row+=1
                    return row+2
                report_row=4
                for side_label,review,side_color in (('A側（PLA）',self.ra,'548235'),('B側（PLB）',self.rb,'2F75B5')):
                    gray_items=[sm for sm in review.samples if sm.get('valid') and sm.get('manual')=='GRAY']
                    dirt_items=[sm for sm in review.samples if sm.get('valid') and (sm.get('transport_dirt') or sm.get('manual')=='搬送汚れ')]
                    report_row=write_side_category(report_row,side_label,'GRAY',gray_items,side_color)
                    report_row=write_side_category(report_row,side_label,'搬送汚れ',dirt_items,side_color)
                for col,w in {'A':8,'B':60,'C':12,'D':14,'E':14,'F':75}.items():cs.column_dimensions[col].width=w
                cs.freeze_panes='A4';progress(42,'A側・B側の分類別工具分析を作成しました')
                def add_photo_sheet(group,category,items,limit,color):
                    sh=wb.create_sheet(f'{group}_{category}画像');sh.sheet_view.showGridLines=False
                    sh.merge_cells('A1:H2');sh['A1']=f'{group} {category} 画像対照（画像別NGツール表示）';sh['A1'].font=Font(size=16,bold=True,color=white);sh['A1'].fill=PatternFill('solid',fgColor=color);sh['A1'].alignment=Alignment(horizontal='center')
                    row=4;shown=0
                    for sm in items:
                        if shown>=limit:break
                        x,y=sm.get('x'),sm.get('y');pics1=(x.get('pics') or {}) if x else {};pics2=(y.get('pics') or {}) if y else {}
                        if not pics1 and not pics2:continue
                        sh.merge_cells(start_row=row,start_column=1,end_row=row,end_column=8)
                        sh.cell(row,1,f'位置 {sm.get("no")}  {device1}={sm.get("j1","")} / {device2}={sm.get("j2","")}')
                        sh.cell(row,1).font=Font(bold=True,color=white);sh.cell(row,1).fill=PatternFill('solid',fgColor=color)
                        for di,(label,item,pics,device_fill) in enumerate(((device1,x,pics1,soft_blue),(device2,y,pics2,soft_green))):
                            lr=row+1+di*6;ir=lr+1
                            rec=item.get('new',{}) if item else {}
                            per_image=rec.get('image_tools',{}) or {};common=rec.get('common_tools',[]) or []
                            for no in range(1,5):
                                col=1+(no-1)*2
                                specific=list(per_image.get(no,[]) or [])
                                parts=[]
                                if specific:parts.append('NG: '+', '.join(specific))
                                if common:parts.append('共通NG: '+', '.join(common))
                                error_text=' / '.join(parts) if parts else 'NGなし'
                                if len(error_text)>90:error_text=error_text[:87].rstrip('、, /_')+'...'
                                sh.merge_cells(start_row=lr,start_column=col,end_row=lr,end_column=col+1)
                                h=sh.cell(lr,col,f'{label} 画像{no}\n{error_text}')
                                h.font=Font(bold=True,color='C00000' if parts else '1F1F1F',size=9)
                                h.fill=PatternFill('solid',fgColor='FCE4D6' if parts else device_fill)
                                h.alignment=Alignment(horizontal='left',vertical='center',wrap_text=True);sh.row_dimensions[lr].height=34
                                sh.merge_cells(start_row=ir,start_column=col,end_row=ir+3,end_column=col+1)
                                bio=_report_image_bytes(pics.get(no))
                                if bio:
                                    img=XLImage(bio);img.anchor=f'{get_column_letter(col)}{ir}';sh.add_image(img)
                                else:sh.cell(ir,col,'画像なし').alignment=Alignment(horizontal='center',vertical='center')
                                for rr in range(ir,ir+4):sh.row_dimensions[rr].height=38
                        row+=14;shown+=1
                    for c in range(1,9):sh.column_dimensions[get_column_letter(c)].width=20
                add_photo_sheet('A側','GRAY',[sm for sm in self.ra.samples if sm.get('manual')=='GRAY'],self.gray_image_limit,'7F8C8D')
                add_photo_sheet('B側','GRAY',[sm for sm in self.rb.samples if sm.get('manual')=='GRAY'],self.gray_image_limit,'7F8C8D')
                add_photo_sheet('A側','搬送汚れ',[sm for sm in self.ra.samples if sm.get('transport_dirt') or sm.get('manual')=='搬送汚れ'],self.dirt_image_limit,'C65911')
                add_photo_sheet('B側','搬送汚れ',[sm for sm in self.rb.samples if sm.get('transport_dirt') or sm.get('manual')=='搬送汚れ'],self.dirt_image_limit,'C65911')
                # ------------------------------------------------------------
                # 必須シート：PLA/PLB統合 NGツール画像対照
                # 各ツールについて最大設定数のサンプルを選び、各画像の上に具体的な
                # NGツールを表示する。対象ツールそのものは赤色で強調する。
                # ------------------------------------------------------------
                candidate_tools={}
                for group,review in (('A側',self.ra),('B側',self.rb)):
                    for sm in review.samples:
                        if not sm.get('valid') or sm.get('excluded'):continue
                        names=[]
                        for side in ('x','y'):
                            item=sm.get(side)
                            if item:names.extend(item.get('new',{}).get('tools',[]) or [])
                        for tool in dict.fromkeys(str(v).strip() for v in names if str(v).strip()):
                            if not is_aggregate_judgement_tool(tool):candidate_tools.setdefault(tool,[]).append((group,sm))
                ng_sheet=wb.create_sheet('NGツール画像対照');ng_sheet.sheet_view.showGridLines=False
                ng_sheet.merge_cells('A1:H2');ng_sheet['A1']=f'PLA・PLB統合 NGツール画像対照  {device1} vs {device2}'
                ng_sheet['A1'].font=Font(size=18,bold=True,color=white);ng_sheet['A1'].fill=PatternFill('solid',fgColor=navy);ng_sheet['A1'].alignment=Alignment(horizontal='center')
                ng_sheet.merge_cells('A3:H3');ng_sheet['A3']=f'各NGツール最大 {self.ng_tool_image_limit} 組。画像見出しに、その画像固有のNGツールと共通NGツールを表示します。'
                ng_sheet['A3'].font=Font(color='666666');ng_sheet['A3'].alignment=Alignment(wrap_text=True)
                ng_row=5
                for tool,entries in sorted(candidate_tools.items(),key=lambda kv:(-len(kv[1]),kv[0])):
                    selected=entries[:self.ng_tool_image_limit]
                    for index,(group,sm) in enumerate(selected,1):
                        x,y=sm.get('x'),sm.get('y');pics1=(x.get('pics') or {}) if x else {};pics2=(y.get('pics') or {}) if y else {}
                        if not pics1 and not pics2:continue
                        ng_sheet.merge_cells(start_row=ng_row,start_column=1,end_row=ng_row,end_column=8)
                        title=ng_sheet.cell(ng_row,1,f'NGツール：{tool}  |  {group} 位置 {sm.get("no")}  |  組 {index}/{len(selected)}  |  {device1}={sm.get("j1","")} / {device2}={sm.get("j2","")}')
                        title.font=Font(bold=True,color=white);title.fill=PatternFill('solid',fgColor=navy)
                        for di,(label,item,pics,device_fill) in enumerate(((device1,x,pics1,soft_blue),(device2,y,pics2,soft_green))):
                            lr=ng_row+1+di*6;ir=lr+1
                            rec=item.get('new',{}) if item else {};per_image=rec.get('image_tools',{}) or {};common=rec.get('common_tools',[]) or []
                            for no in range(1,5):
                                col=1+(no-1)*2;specific=list(per_image.get(no,[]) or [])
                                parts=[]
                                if specific:parts.append('NG: '+', '.join(specific))
                                if common:parts.append('共通NG: '+', '.join(common))
                                error_text=' / '.join(parts) if parts else 'NGなし'
                                focus_hit=tool in specific or tool in common
                                if len(error_text)>90:error_text=error_text[:87].rstrip('、, /_')+'...'
                                ng_sheet.merge_cells(start_row=lr,start_column=col,end_row=lr,end_column=col+1)
                                hc=ng_sheet.cell(lr,col,f'{label} 画像{no}\n{error_text}')
                                hc.font=Font(bold=True,color='C00000' if focus_hit else ('9C0006' if parts else '1F1F1F'),size=9)
                                hc.fill=PatternFill('solid',fgColor='F4CCCC' if focus_hit else ('FCE4D6' if parts else device_fill))
                                hc.alignment=Alignment(horizontal='left',vertical='center',wrap_text=True);ng_sheet.row_dimensions[lr].height=36
                                ng_sheet.merge_cells(start_row=ir,start_column=col,end_row=ir+3,end_column=col+1)
                                bio=_report_image_bytes(pics.get(no))
                                if bio:
                                    img=XLImage(bio);img.anchor=f'{get_column_letter(col)}{ir}';ng_sheet.add_image(img)
                                else:ng_sheet.cell(ir,col,'画像なし').alignment=Alignment(horizontal='center',vertical='center')
                                for rr in range(ir,ir+4):ng_sheet.row_dimensions[rr].height=38
                        ng_row+=14
                for c in range(1,9):ng_sheet.column_dimensions[get_column_letter(c)].width=20
                ng_sheet.freeze_panes='A5'
                progress(86,'分類画像とNGツール画像対照を作成しました')
                wb.save(path);progress(100,'完了')
                self.after(0,lambda:(win.destroy(),messagebox.showinfo('出力完了',f'PLA・PLB統合レポートを保存しました。\n{path}')))
            except Exception as exc:
                self.after(0,lambda e=exc:(win.destroy(),messagebox.showerror('出力エラー',f'{type(e).__name__}: {e}')))
        threading.Thread(target=worker,daemon=True).start()

    def export_combined_results(self):
        """PLAとPLBの比較結果を1つのExcelブックに統合して出力する。"""
        if not self.ra.samples or not self.rb.samples:
            messagebox.showwarning('確認','PLAとPLBの両方で先に「比較実行」を行ってください。')
            return
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font,PatternFill,Alignment,Border,Side
            from openpyxl.utils import get_column_letter
        except ImportError:
            messagebox.showerror('エラー','Excel出力には openpyxl が必要です。\npip install openpyxl')
            return
        path=filedialog.asksaveasfilename(
            title='機差評価総合結果を保存',
            initialfile=f'機差評価総合結果_{time.strftime("%Y%m%d_%H%M%S")}.xlsx',
            defaultextension='.xlsx',
            filetypes=[('Excel','*.xlsx')]
        )
        if not path:return
        try:
            target_rate=self.target_rate();wb=Workbook();overview=wb.active;overview.title='総合集計'
            navy='1F4E78';blue='2F75B5';white='FFFFFF';green='548235';red='C00000';orange='C65911';soft_green='E2F0D9';soft_blue='D9E2F3';soft_red='FCE4D6';soft_orange='FFF2CC';soft_gray='F3F6F9';line='D9E2F3'
            thin=Side(style='thin',color=line)
            overview.sheet_view.showGridLines=False
            overview.merge_cells('A1:H2');overview['A1']=f'機差評価総合結果  {self.device_name(1)} vs {self.device_name(2)}';overview['A1'].font=Font(size=22,bold=True,color=white);overview['A1'].fill=PatternFill('solid',fgColor=navy);overview['A1'].alignment=Alignment(horizontal='center',vertical='center')
            overview.merge_cells('A3:H3');overview['A3']=f'出力日時：{time.strftime("%Y/%m/%d %H:%M:%S")}    比較対象：{self.device_name(1)} vs {self.device_name(2)}';overview['A3'].font=Font(color='666666');overview['A3'].alignment=Alignment(horizontal='right')
            headers=['区分','最終対象数','一致数','不一致数','一致率','目標一致率','目標差','達成判定']
            for col,label in enumerate(headers,1):
                c=overview.cell(5,col,label);c.font=Font(bold=True,color=white);c.fill=PatternFill('solid',fgColor=blue);c.alignment=Alignment(horizontal='center')
            combined={'valid':0,'same':0,'gray':0,'excluded':0}
            for row,(name,review,fill) in enumerate((('PLA',self.ra,soft_green),('PLB',self.rb,soft_blue)),6):
                st=review.stats;valid=st.get('gray_valid',0);same=st.get('gray_same',0);diff=valid-same;gray=st.get('gray_count',0);excluded=st.get('excluded',0)
                rate=(same/valid if valid else 0);vals=[name,valid,same,diff,rate,target_rate,rate-target_rate,'達成' if rate>=target_rate else '未達']
                for col,value in enumerate(vals,1):
                    c=overview.cell(row,col,value);c.fill=PatternFill('solid',fgColor=fill);c.border=Border(bottom=thin);c.alignment=Alignment(horizontal='center')
                overview.cell(row,5).number_format='0.00%';overview.cell(row,6).number_format='0.00%';overview.cell(row,7).number_format='+0.00%;-0.00%;0.00%'
                combined['valid']+=valid;combined['same']+=same;combined['gray']+=gray;combined['excluded']+=excluded
            row=8;valid=combined['valid'];same=combined['same'];diff=valid-same
            rate=(same/valid if valid else 0);vals=['PLA + PLB',valid,same,diff,rate,target_rate,rate-target_rate,'達成' if rate>=target_rate else '未達']
            for col,value in enumerate(vals,1):
                c=overview.cell(row,col,value);c.font=Font(size=12,bold=True,color=green if col in (1,2,3,5) else (red if col in (4,6) else '1F1F1F'));c.fill=PatternFill('solid',fgColor='FFFFFF');c.border=Border(top=Side(style='medium',color=navy),bottom=thin);c.alignment=Alignment(horizontal='center')
            overview.cell(row,5).number_format='0.00%';overview.cell(row,6).number_format='0.00%';overview.cell(row,7).number_format='+0.00%;-0.00%;0.00%'
            overview.merge_cells('A11:H12');overview['A11']='PLA比較結果とPLB比較結果は同一ファイル内の別シートに収録されています。淡緑色のタブはPLA、淡青色のタブはPLBです。';overview['A11'].alignment=Alignment(wrap_text=True,vertical='center');overview['A11'].font=Font(color='666666')
            for col,width in {'A':18,'B':16,'C':13,'D':13,'E':14,'F':14,'G':16,'H':19}.items():overview.column_dimensions[col].width=width
            overview.freeze_panes='A5';overview.sheet_properties.tabColor='1F4E78'

            def add_result_sheet(title,review,tab_color,row_fill):
                ws=wb.create_sheet(title);ws.sheet_properties.tabColor=tab_color;ws.sheet_view.showGridLines=False
                ws.merge_cells('A1:N2');ws['A1']=f'{title}  {self.device_name(1)} vs {self.device_name(2)} 比較結果';ws['A1'].font=Font(size=18,bold=True,color=white);ws['A1'].fill=PatternFill('solid',fgColor=navy);ws['A1'].alignment=Alignment(horizontal='center',vertical='center')
                headers=['位置','行','列',f'{self.device_name(1)}画像時刻',f'{self.device_name(1)}判定',f'{self.device_name(2)}画像時刻',f'{self.device_name(2)}判定','人判定','一致','分類','統計除外',f'{self.device_name(1)} NGツール',f'{self.device_name(2)} NGツール','備考']
                for col,label in enumerate(headers,1):
                    c=ws.cell(4,col,label);c.font=Font(bold=True,color=white);c.fill=PatternFill('solid',fgColor=blue);c.alignment=Alignment(horizontal='center',vertical='center')
                for row,sample in enumerate(review.samples,5):
                    x,y=sample.get('x'),sample.get('y')
                    category='搬送汚れ' if sample.get('transport_dirt') else ('GRAY' if sample.get('manual')=='GRAY' else ('不一致' if sample.get('valid') and not sample.get('same') else ''))
                    vals=[sample.get('no'),(sample.get('no',1)-1)//20+1,pallet_physical_column(sample.get('no',1)),x['old']['ts'] if x else '',sample.get('j1',''),y['old']['ts'] if y else '',sample.get('j2',''),sample.get('manual',''),'○' if sample.get('same') else '',category,'対象外' if sample.get('excluded') else '',', '.join(x['new']['tools']) if x else '',', '.join(y['new']['tools']) if y else '',sample.get('auto_gray_reason','')]
                    for col,value in enumerate(vals,1):
                        c=ws.cell(row,col,value);c.fill=PatternFill('solid',fgColor=row_fill if row%2 else 'FFFFFF');c.border=Border(bottom=thin);c.alignment=Alignment(vertical='center',wrap_text=col in (12,13,14))
                    if category=='不一致':ws.cell(row,10).font=Font(bold=True,color=red)
                    elif category=='搬送汚れ':ws.cell(row,10).font=Font(bold=True,color='C65911')
                widths=[9,7,7,23,11,23,11,12,8,14,10,38,38,20]
                for col,width in enumerate(widths,1):ws.column_dimensions[get_column_letter(col)].width=width
                ws.freeze_panes='A5';ws.auto_filter.ref=f'A4:N{len(review.samples)+4}'
                ws.sheet_properties.pageSetUpPr.fitToPage=True;ws.page_setup.fitToWidth=1;ws.page_setup.fitToHeight=0;ws.page_setup.orientation='landscape'

            add_result_sheet('PLA比較結果',self.ra,'E2F0D9',soft_green)
            add_result_sheet('PLB比較結果',self.rb,'D9E2F3',soft_blue)
            wb.save(path)
            messagebox.showinfo('出力完了',f'機差評価総合結果を保存しました。\n{path}')
        except Exception as exc:
            messagebox.showerror('出力エラー',f'機差評価総合結果を出力できませんでした。\n\n{type(exc).__name__}: {exc}')

    def _all_backup_root(self):
        """全選択バックアップ専用の固定フォルダー。既存設定保存とは完全に分離する。"""
        root=Path(__file__).resolve().parent/'全選択バックアップ'
        root.mkdir(parents=True,exist_ok=True)
        return root

    def _all_selection_payload(self):
        lanes={}
        for key,lane in self.lanes.items():
            editor=self.editors[key]
            lanes[key]={
                'name':lane.name,
                'old_csv':editor.ov.get().strip(),
                'new_csv':editor.nv.get().strip(),
                'photo_folder':editor.pv.get().strip(),
                'blank_positions':sorted(lane.blanks),
                'reversed_rows':[r+1 for r in sorted(lane.rev)],
                'old_record_count':len(lane.old['records']) if lane.old else 0,
                'new_record_count':len(lane.new['records']) if lane.new else 0,
            }
        reviews={}
        for key,review in (('PLA',self.ra),('PLB',self.rb)):
            overrides=[]
            for identity,value in review.manual_overrides.items():
                try:ts1,ts2=identity
                except Exception:continue
                overrides.append({'device1_timestamp':ts1,'device2_timestamp':ts2,'value':value})
            reviews[key]={
                'gray_positions':sorted(review.gray_positions),
                'gray_folder':review.gray_folder or '',
                'manual_overrides':overrides,
            }
        return {
            'backup_type':'PLA_PLB_ALL_SELECTIONS',
            'version':1,
            'created':time.strftime('%Y-%m-%d %H:%M:%S'),
            'device1_name':self.device_name(1),
            'device2_name':self.device_name(2),
            'target_rate':self.target_rate(),
            'gray_image_limit':self.gray_image_limit,
            'dirt_image_limit':self.dirt_image_limit,
            'ng_tool_image_limit':self.ng_tool_image_limit,
            'fixed_folders':dict(getattr(self,'fixed_folders',{})),
            'lanes':lanes,
            'reviews':reviews,
        }

    def save_all_selection_backup(self):
        """現在の全選択・設定を1ファイルへ保存。既存の基準/位置設定は変更しない。"""
        try:
            payload=self._all_selection_payload()
            root=self._all_backup_root()
            stamp=time.strftime('%Y%m%d_%H%M%S')
            d1=self._zip_safe_name(self.device_name(1));d2=self._zip_safe_name(self.device_name(2))
            folder=root/f'{stamp}_{d1}_vs_{d2}'
            folder.mkdir(parents=True,exist_ok=False)
            path=folder/'全選択バックアップ.json'
            path.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
            # Copy existing independent settings as snapshots, but never replace them.
            copied=[]
            for source in (
                self.device_name_path,
                Path(__file__).resolve().parent/'PLA_PLB_fixed_folders.json',
                Path(__file__).resolve().parent/'gray_memory_PLA.json',
                Path(__file__).resolve().parent/'gray_memory_PLB.json',
            ):
                try:
                    if Path(source).is_file():
                        shutil.copy2(source,folder/Path(source).name);copied.append(Path(source).name)
                except Exception:pass
            readme=(
                'PLA / PLB 二装置対照ツール 全選択バックアップ\n\n'
                f'作成日時: {payload["created"]}\n'
                f'比較対象: {payload["device1_name"]} vs {payload["device2_name"]}\n'
                '保存内容: 旧CSV、新CSV、画像フォルダー、欠損位置、反転行、装置名、目標一致率、'
                '画像出力上限、固定設定フォルダー、GRAY位置、GRAYフォルダー、人工判定。\n'
                'CSVおよび画像本体はコピーしません。パスと選択状態を保存します。\n'
                '既存の「基準設定保存」「位置設定保存」はそのまま独立して使用できます。\n'
            )
            (folder/'バックアップ内容.txt').write_text(readme,encoding='utf-8')
            messagebox.showinfo('全選択バックアップ',f'現在の全選択を保存しました。\n\n{path}')
            try:
                if os.name=='nt':os.startfile(folder)
            except Exception:pass
        except Exception as exc:
            messagebox.showerror('全選択バックアップ',f'バックアップに失敗しました。\n{type(exc).__name__}: {exc}')

    def load_all_selection_backup(self):
        """固定バックアップフォルダーを開き、選択した子フォルダーから全設定を復元。"""
        root=self._all_backup_root()
        folder=filedialog.askdirectory(title='復元する全選択バックアップフォルダーを選択',initialdir=str(root),mustexist=True)
        if not folder:return
        path=Path(folder)/'全選択バックアップ.json'
        if not path.is_file():
            messagebox.showerror('全選択を復元',f'選択フォルダーに全選択バックアップ.jsonがありません。\n{folder}')
            return
        try:
            data=json.loads(path.read_text(encoding='utf-8-sig'))
            if data.get('backup_type')!='PLA_PLB_ALL_SELECTIONS':
                raise ValueError('全選択バックアップ形式ではありません。')

            self.device1_name.set(str(data.get('device1_name','装置1')))
            self.device2_name.set(str(data.get('device2_name','装置2')))
            self.target_rate_var.set(f"{float(data.get('target_rate',0.99))*100:.2f}%")
            self.gray_image_limit=int(data.get('gray_image_limit',5))
            self.dirt_image_limit=int(data.get('dirt_image_limit',5))
            self.ng_tool_image_limit=int(data.get('ng_tool_image_limit',2))
            fixed=data.get('fixed_folders',{})
            if isinstance(fixed,dict) and hasattr(self,'fixed_folders'):
                self.fixed_folders.update({k:str(v or '') for k,v in fixed.items() if k in ('base_folder','position_folder')})
                _save_fixed_folder_prefs(self.fixed_folders)
                self._update_fixed_folder_labels()
            self.save_device_names();self.save_target_rate()

            load_errors=[]
            for key,lane in self.lanes.items():
                cfg=data.get('lanes',{}).get(key,{})
                editor=self.editors[key]
                editor.ov.set(str(cfg.get('old_csv','')))
                editor.nv.set(str(cfg.get('new_csv','')))
                editor.pv.set(str(cfg.get('photo_folder','')))
                lane.blanks={int(x) for x in cfg.get('blank_positions',[]) if 1<=int(x)<=CAP}
                lane.rev={int(x)-1 for x in cfg.get('reversed_rows',[]) if 1<=int(x)<=NROW}
                editor.sync_reverse_vars()
                old_path=editor.ov.get().strip();new_path=editor.nv.get().strip();photo_path=editor.pv.get().strip()
                try:
                    if old_path and new_path and photo_path and os.path.isfile(old_path) and os.path.isfile(new_path) and os.path.isdir(photo_path):
                        old,new=read_csv(old_path),read_csv(new_path);pics=scan_pics(photo_path)
                        lane.old,lane.new,lane._photo_index=old,new,pics
                        lane.items=align_old_new_records(old['records'],new['records'],pics)
                    elif old_path and photo_path and os.path.isfile(old_path) and os.path.isdir(photo_path):
                        editor.load_old_and_photos_only()
                    else:
                        lane.old=lane.new=None;lane.items=[];lane.final=[]
                    editor.refresh()
                except Exception as exc:
                    load_errors.append(f'{lane.name}: {exc}')

            for group,review in (('PLA',self.ra),('PLB',self.rb)):
                cfg=data.get('reviews',{}).get(group,{})
                review.gray_positions={int(x) for x in cfg.get('gray_positions',[]) if 1<=int(x)<=CAP}
                review.gray_folder=str(cfg.get('gray_folder','') or '')
                review.manual_overrides={}
                for item in cfg.get('manual_overrides',[]):
                    ts1=str(item.get('device1_timestamp',''));ts2=str(item.get('device2_timestamp',''))
                    if ts1 and ts2:review.manual_overrides[(ts1,ts2)]=str(item.get('value',''))
                review._save_gray_memory();review.clear()

            self.relabel();self.changed()
            message='全選択を復元しました。\n\n'+str(path)
            if load_errors:message+='\n\n自動読込できなかった項目：\n'+'\n'.join(load_errors)
            messagebox.showwarning('全選択を復元',message) if load_errors else messagebox.showinfo('全選択を復元',message)
        except Exception as exc:
            messagebox.showerror('全選択を復元',f'復元に失敗しました。\n{type(exc).__name__}: {exc}')

    def save_position_config(self):
        path=filedialog.asksaveasfilename(title='欠損位置・反転行設定を保存',defaultextension='.json',filetypes=[('JSON','*.json')],initialfile='PLA_PLB_position_config.json')
        if not path:return
        data={'version':1,'created':time.strftime('%Y-%m-%d %H:%M:%S'),'layout':'snake_20_columns','lanes':{}}
        for key,lane in self.lanes.items():
            data['lanes'][key]={'name':lane.name,'blank_positions':sorted(lane.blanks),'reversed_rows':[r+1 for r in sorted(lane.rev)],'record_count':len(lane.items)}
        Path(path).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
        messagebox.showinfo('OK',path)

    def load_position_config(self):
        path=filedialog.askopenfilename(title='欠損位置・反転行設定を読込',filetypes=[('JSON','*.json'),('All','*.*')])
        if not path:return
        try:
            data=json.loads(Path(path).read_text(encoding='utf-8-sig'))
            for key,lane in self.lanes.items():
                cfg=data.get('lanes',{}).get(key)
                if not cfg:continue
                blanks={int(x) for x in cfg.get('blank_positions',[]) if 1<=int(x)<=500}
                rev={int(x)-1 for x in cfg.get('reversed_rows',[]) if 1<=int(x)<=25}
                if lane.items and len(blanks)!=lane.need:
                    raise ValueError(f'{lane.name}: saved blanks={len(blanks)}, required={lane.need}')
                lane.blanks=blanks;lane.rev=rev
                editor=self.editors[key]
                for i,var in enumerate(editor.rvars):var.set(i in rev)
                editor.refresh()
            self.changed()
            messagebox.showinfo('OK',path)
        except Exception as exc:
            messagebox.showerror('Error',str(exc))

    def save_base_config(self):
        path=filedialog.asksaveasfilename(
            title='旧CSV・画像・欠損位置・反転行設定を保存',
            defaultextension='.json',filetypes=[('JSON','*.json')],
            initialfile='PLA_PLB_base_config.json'
        )
        if not path:return
        data={'version':3,'created':time.strftime('%Y-%m-%d %H:%M:%S'),'layout':'snake_20_columns','lanes':{}}
        for key,lane in self.lanes.items():
            editor=self.editors[key]
            data['lanes'][key]={
                'name':lane.name,
                'old_csv':editor.ov.get().strip(),
                'photo_folder':editor.pv.get().strip(),
                'blank_positions':sorted(lane.blanks),
                'reversed_rows':[r+1 for r in sorted(lane.rev)],
                'record_count':len(lane.old['records']) if lane.old else 0
            }
        Path(path).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
        messagebox.showinfo('OK',path)

    def load_base_config(self):
        path=filedialog.askopenfilename(
            title='旧CSV・画像・欠損位置・反転行設定を読込',
            filetypes=[('JSON','*.json'),('All','*.*')]
        )
        if not path:return
        errors=[];loaded=[]
        try:
            data=json.loads(Path(path).read_text(encoding='utf-8-sig'))
            if data.get('layout') not in (None,'snake_20_columns'):
                raise ValueError('設定ファイルは20列蛇行配列ではありません。')
            for key,lane in self.lanes.items():
                cfg=data.get('lanes',{}).get(key)
                if not cfg:continue
                editor=self.editors[key]
                old_path=cfg.get('old_csv','');photo_path=cfg.get('photo_folder','')
                editor.ov.set(old_path);editor.pv.set(photo_path)
                lane.blanks={int(x) for x in cfg.get('blank_positions',[]) if 1<=int(x)<=500}
                lane.rev={int(x)-1 for x in cfg.get('reversed_rows',[]) if 1<=int(x)<=25}
                editor.sync_reverse_vars()
                try:
                    editor.load_old_and_photos_only()
                    expected=CAP-len(lane.old['records'])
                    if len(lane.blanks)!=expected:
                        raise ValueError(f'空白数={len(lane.blanks)}，旧CSV需要={expected}')
                    editor.refresh();loaded.append(lane.name)
                except Exception as exc:
                    errors.append(f'{lane.name}: {exc}')
            self.changed()
            message='自動読込完了：\n'+'\n'.join(loaded)
            if errors:message+='\n\n未読込項目：\n'+'\n'.join(errors)
            messagebox.showwarning('Result',message) if errors else messagebox.showinfo('OK',message)
        except Exception as exc:
            messagebox.showerror('Error',str(exc))

    @staticmethod
    def _zip_safe_name(text):
        return re.sub(r'[\\/:*?"<>|]', '_', str(text).strip()) or '未設定'

    def _zip_entries_for_lane_csv(self, lane_key, csv_kind):
        """Return CSV path and images corresponding to its records.

        old: direct timestamp match through old record -> pics.
        new: use align_old_new_records result, therefore new CSV records retain the
             image set associated by sequence with the old positioning CSV.
        """
        lane=self.lanes[lane_key];editor=self.editors[lane_key]
        csv_path=editor.ov.get().strip() if csv_kind=='old' else editor.nv.get().strip()
        if not csv_path or not os.path.isfile(csv_path):
            raise FileNotFoundError(f'{lane.name} {csv_kind.upper()} CSVが見つかりません：{csv_path}')
        rows=[];seen=set()
        if csv_kind=='old':
            source=(lane.old or read_csv(csv_path))['records']
            photo_index=getattr(lane,'_photo_index',scan_pics(editor.pv.get().strip()))
            for rec in source:
                pics=photo_index.get(rec.get('key',''),{})
                paths=[p for _,p in sorted(pics.items()) if p and os.path.isfile(p)]
                rows.append((rec.get('ts',''),rec.get('ts',''),rec.get('key',''),paths))
        else:
            if lane.items:
                for item in lane.items:
                    if not item: continue
                    rec=item.get('new') or {};old=item.get('old') or {}
                    pics=item.get('pics') or {}
                    paths=[p for _,p in sorted(pics.items()) if p and os.path.isfile(p)]
                    rows.append((rec.get('ts',''),old.get('ts',''),old.get('key',''),paths))
            else:
                # Auto-load for ZIP without requiring comparison screen first.
                old=lane.old or read_csv(editor.ov.get().strip())
                new=lane.new or read_csv(csv_path)
                photo_index=getattr(lane,'_photo_index',scan_pics(editor.pv.get().strip()))
                items=align_old_new_records(old['records'],new['records'],photo_index)
                for item in items:
                    if not item: continue
                    rec=item.get('new') or {};old_rec=item.get('old') or {}
                    paths=[p for _,p in sorted((item.get('pics') or {}).items()) if p and os.path.isfile(p)]
                    rows.append((rec.get('ts',''),old_rec.get('ts',''),old_rec.get('key',''),paths))
        unique=[]
        for csv_ts,image_ts,key,paths in rows:
            kept=[]
            for path in paths:
                ap=os.path.abspath(path)
                if ap not in seen: seen.add(ap);kept.append(path)
            unique.append((csv_ts,image_ts,key,kept))
        return csv_path,unique

    def open_csv_image_zip_dialog(self):
        win=tk.Toplevel(self);win.title('CSV・対応画像ZIP作成');win.geometry('900x650');win.transient(self);win.grab_set()
        main=ttk.Frame(win,padding=12);main.pack(fill='both',expand=True)
        ttk.Label(main,text='選択したCSVごとに1つのZIPを作成します。画像はCSVレコードと対応するタイムスタンプ／旧CSV順序対応だけを収録します。',wraplength=850,justify='left').pack(fill='x',pady=(0,8))
        box=ttk.LabelFrame(main,text='出力対象CSV');box.pack(fill='both',expand=True)
        vars_by_key={}
        labels={'d1a':f'{self.device_name(1)} PLA','d1b':f'{self.device_name(1)} PLB','d2a':f'{self.device_name(2)} PLA','d2b':f'{self.device_name(2)} PLB'}
        for r,key in enumerate(('d1a','d1b','d2a','d2b')):
            ttk.Label(box,text=labels[key],font=('',10,'bold'),width=24).grid(row=r,column=0,sticky='w',padx=8,pady=7)
            for c,kind in enumerate(('old','new'),start=1):
                path=self.editors[key].ov.get().strip() if kind=='old' else self.editors[key].nv.get().strip()
                var=tk.BooleanVar(value=bool(path and os.path.isfile(path)));vars_by_key[(key,kind)]=var
                title='旧CSV（画像時刻で直接照合）' if kind=='old' else '新VISION CSV（旧CSVとの順序対応）'
                ttk.Checkbutton(box,text=f'{title}\n{os.path.basename(path) if path else "未設定"}',variable=var).grid(row=r,column=c,sticky='w',padx=8,pady=5)
        quick=ttk.Frame(main);quick.pack(fill='x',pady=6)
        ttk.Button(quick,text='全選択',command=lambda:[v.set(True) for v in vars_by_key.values()]).pack(side='left')
        ttk.Button(quick,text='全解除',command=lambda:[v.set(False) for v in vars_by_key.values()]).pack(side='left',padx=6)
        out_var=tk.StringVar(value=str(Path(__file__).resolve().parent/'PLA_PLB_CSV画像ZIP'))
        out=ttk.LabelFrame(main,text='ZIP保存先');out.pack(fill='x',pady=6)
        ttk.Entry(out,textvariable=out_var).pack(side='left',fill='x',expand=True,padx=8,pady=8)
        def browse():
            folder=filedialog.askdirectory(title='ZIP保存先を選択',initialdir=out_var.get() or None)
            if folder:out_var.set(folder)
        ttk.Button(out,text='参照',command=browse).pack(side='left',padx=(0,8))
        manifest_var=tk.BooleanVar(value=True)
        ttk.Checkbutton(main,text='manifest.csv（CSV時刻・画像時刻・画像ファイル・照合結果）を追加',variable=manifest_var).pack(anchor='w')
        status=tk.StringVar(value='');ttk.Label(main,textvariable=status,foreground='#555').pack(fill='x',pady=(6,0))
        pb=ttk.Progressbar(main,mode='determinate');pb.pack(fill='x',pady=(4,6))
        buttons=ttk.Frame(main);buttons.pack(fill='x')
        def start():
            selected=[k for k,v in vars_by_key.items() if v.get()]
            if not selected:messagebox.showwarning('ZIP作成','CSVを1つ以上選択してください。',parent=win);return
            folder=out_var.get().strip()
            if not folder:messagebox.showwarning('ZIP作成','保存先を指定してください。',parent=win);return
            runbtn.configure(state='disabled');closebtn.configure(state='disabled');pb.configure(maximum=len(selected),value=0)
            def worker():
                results=[]
                for idx,(lane_key,kind) in enumerate(selected,1):
                    try:
                        csv_path,entries=self._zip_entries_for_lane_csv(lane_key,kind)
                        os.makedirs(folder,exist_ok=True);stamp=time.strftime('%Y%m%d_%H%M%S')
                        name=f'{self._zip_safe_name(labels[lane_key])}_{kind.upper()}_{self._zip_safe_name(Path(csv_path).stem)}_{stamp}.zip'
                        zpath=os.path.join(folder,name);used=set();match_count=0;missing_count=0
                        manifest=[['Lane','CSV_Type','CSV_Timestamp','Image_Timestamp','Image_Key','Image_File','Status']]
                        with zipfile.ZipFile(zpath,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as zf:
                            zf.write(csv_path,arcname='CSV/'+os.path.basename(csv_path))
                            for csv_ts,img_ts,key,paths in entries:
                                if not paths:
                                    missing_count+=1;manifest.append([labels[lane_key],kind,csv_ts,img_ts,key,'','IMAGE_NOT_FOUND']);continue
                                for path in paths:
                                    arc='Images/'+os.path.basename(path)
                                    base,ext=os.path.splitext(arc);n=1
                                    while arc in used:arc=f'{base}_{n:03d}{ext}';n+=1
                                    used.add(arc);zf.write(path,arcname=arc);match_count+=1
                                    manifest.append([labels[lane_key],kind,csv_ts,img_ts,key,os.path.basename(path),'MATCH'])
                            if manifest_var.get():
                                buf=io.StringIO(newline='');csv.writer(buf,lineterminator='\n').writerows(manifest);zf.writestr('manifest.csv',buf.getvalue().encode('utf-8-sig'))
                            readme=f'対象: {labels[lane_key]} {kind.upper()}\nCSV: {os.path.basename(csv_path)}\nCSVレコード: {len(entries)}\n一致画像: {match_count}\n画像未検出レコード: {missing_count}\n'
                            zf.writestr('README.txt',readme.encode('utf-8-sig'))
                        results.append(f'{labels[lane_key]} {kind.upper()}: 画像{match_count}枚 → {zpath}')
                    except Exception as exc:results.append(f'{labels[lane_key]} {kind.upper()}: エラー {exc}')
                    self.after(0,lambda i=idx,t=f'{idx}/{len(selected)} 完了':(pb.configure(value=i),status.set(t)))
                self.after(0,lambda:(messagebox.showinfo('ZIP作成完了','\n'.join(results),parent=win),win.destroy()))
            threading.Thread(target=worker,daemon=True).start()
        runbtn=ttk.Button(buttons,text='選択したCSVを個別ZIP化',command=start);runbtn.pack(side='left')
        closebtn=ttk.Button(buttons,text='閉じる',command=win.destroy);closebtn.pack(side='right')

    def export_all(self):
        try:[x.build() for x in self.lanes.values()]
        except Exception as e:messagebox.showwarning('Info',str(e));return
        folder=filedialog.askdirectory()
        if not folder:return
        stamp=time.strftime('%Y%m%d_%H%M%S')
        for k,l in self.lanes.items():
            for typ,data in (('old',l.old),('new',l.new)):
                blank=['']*data['width'];path=os.path.join(folder,f'{k}_{typ}_{stamp}.csv')
                with open(path,'w',encoding=data['encoding'],newline='') as f:csv.writer(f,lineterminator='\n').writerows([blank[:] if x is None else x[typ]['row'] for x in l.final])
        messagebox.showinfo('OK',folder)


# ============================================================
# Performance patch: fast manual classification and sorting
# ============================================================
def _review_category(sample):
    if sample.get('manual') == 'GRAY' or sample.get('auto_gray'):
        return 'GRAY'
    if sample.get('transport_dirt') or sample.get('manual') == '搬送汚れ':
        return '搬送汚れ'
    if sample.get('manual') == 'NG':
        return 'NG'
    if sample.get('manual') == 'OK':
        return 'OK'
    return '未判定'


def _review_sort_key(sample):
    # Category groups, then original Pallet position.
    order = {'GRAY': 0, '搬送汚れ': 1, 'NG': 2, 'OK': 3, '未判定': 4}
    return order.get(_review_category(sample), 9), sample.get('no', 999999)


def fast_update_tree_row(self, sample_index):
    if sample_index < 0 or sample_index >= len(self.samples):
        return
    sample = self.samples[sample_index]
    iid = str(sample_index)
    if not self.tree.exists(iid):
        return

    values = list(self.tree.item(iid, 'values'))
    # Current compact V2 has manual at column index 7 and status at index 9.
    if len(values) > 7:
        values[7] = sample.get('manual', '')
    if len(values) > 9:
        if sample.get('transport_dirt'):
            values[9] = '搬送汚れ'
        elif sample.get('auto_gray'):
            values[9] = sample.get('auto_gray_reason', 'AUTO_GRAY')

    category = _review_category(sample)
    if category == 'GRAY':
        tag = 'gray'
    elif category == '搬送汚れ':
        tag = 'dirt'
    elif sample.get('valid') and not sample.get('same'):
        tag = 'bad'
    else:
        tag = ''
    self.tree.item(iid, values=values, tags=(tag,))


def fast_sort_by_classification(self):
    """Move existing rows only. Do not recreate Treeview or reload images."""
    if not self.samples:
        return
    selected = set(self.tree.selection())
    focus = self.tree.focus()
    ordered = sorted(range(len(self.samples)), key=lambda i: _review_sort_key(self.samples[i]))
    for display_index, sample_index in enumerate(ordered):
        iid = str(sample_index)
        if self.tree.exists(iid):
            self.tree.move(iid, '', display_index)
    existing = [iid for iid in selected if self.tree.exists(iid)]
    if existing:
        self.tree.selection_set(existing)
    if focus and self.tree.exists(focus):
        self.tree.focus(focus)
        self.tree.see(focus)


def fast_manual(self, value):
    """Update only selected samples, then calculate stats once."""
    selected = tuple(self.tree.selection())
    if not selected:
        return

    changed = []
    for iid in selected:
        try:
            index = int(iid)
        except ValueError:
            continue
        if not (0 <= index < len(self.samples)):
            continue
        sample = self.samples[index]
        if not sample.get('valid'):
            continue

        sample['manual'] = value
        if value in ('OK', 'NG', 'GRAY'):
            # Explicit human judgment overrides automatic transport dirt exclusion.
            sample['transport_dirt'] = False
            sample['excluded'] = False
            if value != 'GRAY':
                sample['auto_gray'] = False
                sample['auto_gray_reason'] = ''
            # Remember this judgment by (ts1, ts2) identity so it survives future
            # re-runs of "生成对照" (compare) and blank/reverse edits, until the
            # user manually picks a different value for the same sample.
            key = self._sample_key(sample.get('x'), sample.get('y'))
            if key is not None:
                self.manual_overrides[key] = value
            no = sample.get('no')
            if value == 'GRAY':
                if no is not None and no not in self.gray_positions:
                    self.gray_positions.add(no)
                    self._save_gray_memory()
                self._copy_gray_photos(sample)
            elif no in self.gray_positions:
                self.gray_positions.discard(no)
                self._save_gray_memory()
        changed.append(index)

    for index in changed:
        fast_update_tree_row(self, index)

    # Statistics over 500 Python dicts is cheap. Avoid full Treeview rebuild.
    self.calc()
    if getattr(self, 'auto_class_sort_var', None) is None or self.auto_class_sort_var.get():
        fast_sort_by_classification(self)
    else:
        self.tree.selection_set([str(i) for i in changed if self.tree.exists(str(i))])


def _fast_review_build_wrapper(original_build):
    def wrapped(self):
        original_build(self)
        self.auto_class_sort_var = tk.BooleanVar(value=False)
        sortbar = ttk.Frame(self.frame)
        children = self.frame.winfo_children()
        if children:
            sortbar.pack(fill='x', padx=4, pady=(2, 4), before=children[0])
        else:
            sortbar.pack(fill='x', padx=4, pady=(2, 4))
        ttk.Checkbutton(
            sortbar,
            text='人判定後に自動分類',
            variable=self.auto_class_sort_var,
        ).pack(side='left')
        ttk.Button(
            sortbar,
            text='分類順に並べる',
            command=lambda: fast_sort_by_classification(self),
        ).pack(side='left', padx=6)
        ttk.Label(
            sortbar,
            text='順序：GRAY → 搬送汚れ → NG → OK → 未判定',
        ).pack(side='left', padx=8)
    return wrapped


# Apply monkey patch before App is instantiated.
Review._original_build_before_fast_patch = Review.build
Review.build = _fast_review_build_wrapper(Review.build)
Review.manual = fast_manual
Review.fast_sort_by_classification = fast_sort_by_classification
Review.fast_update_tree_row = fast_update_tree_row




# ============================================================
# Large scrollbar UI patch
# ============================================================
def _install_large_scrollbar_style(root, width=28):
    """Install large horizontal and vertical ttk scrollbar styles."""
    style = ttk.Style(root)
    try:
        current_theme = style.theme_use()
    except Exception:
        current_theme = ''

    # The width option is respected by common Windows themes.
    style.configure(
        'Large.Vertical.TScrollbar',
        width=width,
        arrowsize=width,
        borderwidth=2,
        relief='raised',
    )
    style.configure(
        'Large.Horizontal.TScrollbar',
        width=width,
        arrowsize=width,
        borderwidth=2,
        relief='raised',
    )

    # Also enlarge the default style so dynamically created statistics windows
    # and any existing code using ttk.Scrollbar receive the same improvement.
    style.configure('Vertical.TScrollbar', width=width, arrowsize=width)
    style.configure('Horizontal.TScrollbar', width=width, arrowsize=width)


def _apply_large_scrollbars_recursive(widget):
    """Apply the large style to all current and future-compatible scrollbars."""
    try:
        if widget.winfo_class() == 'TScrollbar':
            orient = str(widget.cget('orient')).lower()
            widget.configure(
                style='Large.Vertical.TScrollbar'
                if orient.startswith('v')
                else 'Large.Horizontal.TScrollbar'
            )
    except Exception:
        pass
    for child in widget.winfo_children():
        _apply_large_scrollbars_recursive(child)


def _large_scrollbar_refresh(root):
    _apply_large_scrollbars_recursive(root)
    # Statistics and review windows can be created later. A low-frequency scan
    # applies the style without affecting image or table performance.
    # 定期的な全ウィジェット走査は大規模Treeviewでカクつくため行わない。
    return


_App_original_init_for_large_scrollbars = App.__init__
def _App_init_with_large_scrollbars(self, *args, **kwargs):
    _App_original_init_for_large_scrollbars(self, *args, **kwargs)
    _install_large_scrollbar_style(self, 28)
    self.after_idle(lambda: _apply_large_scrollbars_recursive(self))
App.__init__ = _App_init_with_large_scrollbars




# ============================================================
# 日本語版 Excel レポート出力
# ============================================================
def _xlsx_safe_image(path, max_w=520, max_h=190):
    from io import BytesIO
    from PIL import Image as PILImage
    if not path or not os.path.isfile(path):
        return None
    with PILImage.open(path) as im:
        im=im.convert('RGB')
        im.thumbnail((max_w,max_h))
        bio=BytesIO();im.save(bio,format='JPEG',quality=84,optimize=True);bio.seek(0)
        return bio


def _sample_first_photo(sample):
    for dev_key,dev_name in (('x','装置1'),('y','装置2')):
        item=sample.get(dev_key)
        if not item:continue
        for image_no,path in sorted((item.get('pics') or {}).items()):
            if path and os.path.isfile(path):return dev_name,image_no,path
    return '',None,None


def export_review_xlsx(self):
    if not self.samples:
        messagebox.showwarning('確認','先に比較を実行してください。');return
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font,PatternFill,Alignment,Border,Side
        from openpyxl.drawing.image import Image as XLImage
        from openpyxl.utils import get_column_letter
    except ImportError:
        messagebox.showerror('エラー','Excel出力には openpyxl が必要です。\npip install openpyxl');return
    path=filedialog.asksaveasfilename(title='検査結果レポートの保存',initialfile=f'{self.name}_検査結果レポート_{time.strftime("%Y%m%d_%H%M%S")}.xlsx',defaultextension='.xlsx',filetypes=[('Excel','*.xlsx')])
    if not path:return
    wb=Workbook();ws=wb.active;ws.title='検査結果一覧';ws.sheet_view.showGridLines=False
    dark='1F4E78';white='FFFFFF';orange='F4B183';gray='D9E1F2';red='F4CCCC';green='E2F0D9'
    ws.merge_cells('A1:N1');ws['A1']=f'{self.name} 検査結果レポート';ws['A1'].font=Font(size=16,bold=True,color=white);ws['A1'].fill=PatternFill('solid',fgColor=dark);ws['A1'].alignment=Alignment(horizontal='center')
    headers=['位置','行','列',f'{device1}画像時刻',f'{device1}判定',f'{device2}画像時刻',f'{device2}判定','人判定','一致','分類','統計除外',f'{device1} NGツール',f'{device2} NGツール','備考']
    for c,h in enumerate(headers,1):
        cell=ws.cell(3,c,h);cell.font=Font(bold=True,color=white);cell.fill=PatternFill('solid',fgColor=dark);cell.alignment=Alignment(horizontal='center')
    for r,sample in enumerate(self.samples,4):
        x,y=sample.get('x'),sample.get('y');category='搬送汚れ' if sample.get('transport_dirt') else ('GRAY' if sample.get('manual')=='GRAY' else ('NG不一致' if sample.get('valid') and not sample.get('same') else ''))
        vals=[sample.get('no'),(sample.get('no',1)-1)//20+1,pallet_physical_column(sample.get('no',1)),x['old']['ts'] if x else '',sample.get('j1',''),y['old']['ts'] if y else '',sample.get('j2',''),sample.get('manual',''),'○' if sample.get('same') else '',category,'対象外' if sample.get('excluded') else '',', '.join(x['new']['tools']) if x else '',', '.join(y['new']['tools']) if y else '',sample.get('auto_gray_reason','')]
        for c,v in enumerate(vals,1):ws.cell(r,c,v)
        fill=PatternFill('solid',fgColor=orange if category=='搬送汚れ' else (gray if category=='GRAY' else (red if category=='NG不一致' else green)))
        if category:
            for c in range(1,15):ws.cell(r,c).fill=fill
    widths=[9,7,7,23,11,23,11,12,8,14,10,38,38,20]
    for i,w in enumerate(widths,1):ws.column_dimensions[get_column_letter(i)].width=w
    ws.freeze_panes='A4';ws.auto_filter.ref=f'A3:N{len(self.samples)+3}'

    def add_category_sheet(title,items,fill_color):
        sh=wb.create_sheet(title);sh.sheet_view.showGridLines=False
        sh.merge_cells('A1:H1');sh['A1']=f'{title} 画像対照（最大5サンプル）';sh['A1'].font=Font(size=15,bold=True,color=white);sh['A1'].fill=PatternFill('solid',fgColor=fill_color);sh['A1'].alignment=Alignment(horizontal='center')
        # One sample = Device 1 four images + Device 2 four images = eight images.
        row=3;added=0
        for sample in items:
            if added>=5:break
            x,y=sample.get('x'),sample.get('y')
            pics1=(x.get('pics') or {}) if x else {};pics2=(y.get('pics') or {}) if y else {}
            if not pics1 and not pics2:continue
            sh.merge_cells(start_row=row,start_column=1,end_row=row,end_column=8)
            sh.cell(row,1,f"位置 {sample.get('no')}   判定：{self.app.device_name(1)}={sample.get('j1','')} / {self.app.device_name(2)}={sample.get('j2','')}   分類：{title}")
            sh.cell(row,1).font=Font(bold=True,color=white);sh.cell(row,1).fill=PatternFill('solid',fgColor=fill_color)
            sh.cell(row+1,1,f'{self.app.device_name(1)} 画像1');sh.cell(row+1,3,f'{self.app.device_name(1)} 画像2');sh.cell(row+1,5,f'{self.app.device_name(1)} 画像3');sh.cell(row+1,7,f'{self.app.device_name(1)} 画像4')
            sh.cell(row+7,1,f'{self.app.device_name(2)} 画像1');sh.cell(row+7,3,f'{self.app.device_name(2)} 画像2');sh.cell(row+7,5,f'{self.app.device_name(2)} 画像3');sh.cell(row+7,7,f'{self.app.device_name(2)} 画像4')
            for c in (1,3,5,7):
                sh.cell(row+1,c).font=Font(bold=True);sh.cell(row+7,c).font=Font(bold=True)
            for device_offset,pics in ((2,pics1),(8,pics2)):
                for image_no in range(1,5):
                    col=1+(image_no-1)*2
                    path=pics.get(image_no)
                    bio=_xlsx_safe_image(path,330,150) if path else None
                    if bio:
                        pic=XLImage(bio);pic.anchor=f'{get_column_letter(col)}{row+device_offset}';sh.add_image(pic)
                    else:
                        sh.cell(row+device_offset,col,'画像なし');sh.cell(row+device_offset,col).alignment=Alignment(horizontal='center',vertical='center')
                    sh.merge_cells(start_row=row+device_offset,start_column=col,end_row=row+device_offset+3,end_column=col+1)
                    sh.row_dimensions[row+device_offset].height=42
                    sh.row_dimensions[row+device_offset+1].height=42
                    sh.row_dimensions[row+device_offset+2].height=42
                    sh.row_dimensions[row+device_offset+3].height=42
            tools1=', '.join(x.get('new',{}).get('tools',[])) if x else ''
            tools2=', '.join(y.get('new',{}).get('tools',[])) if y else ''
            sh.merge_cells(start_row=row+12,start_column=1,end_row=row+12,end_column=8)
            sh.cell(row+12,1,f'NGツール  装置1：{tools1 or "なし"}    装置2：{tools2 or "なし"}')
            sh.cell(row+12,1).alignment=Alignment(wrap_text=True,vertical='top')
            row+=15;added+=1
        for c in range(1,9):sh.column_dimensions[get_column_letter(c)].width=21

    gray_items=[s for s in self.samples if s.get('manual')=='GRAY']
    dirt_items=[s for s in self.samples if s.get('transport_dirt') or s.get('manual')=='搬送汚れ']
    add_category_sheet('GRAY',gray_items,'7F8C8D');add_category_sheet('搬送汚れ',dirt_items,'C65911')

    stats=self.collect_ng_tool_statistics();sh=wb.create_sheet('NGツール別');sh.sheet_view.showGridLines=False
    sh.append(['グループ','装置','順位','NGツール','NGサンプル数','対象サンプル数','比率','元画像番号','代表画像'])
    for cell in sh[1]:cell.font=Font(bold=True,color=white);cell.fill=PatternFill('solid',fgColor=dark)
    row=2
    for device,key,side in (('装置1','d1_base','x'),('装置2','d2_base','y')):
        entries=stats.get(key,{})
        ranked=sorted(entries.items(),key=lambda kv:(-kv[1].get('count',0),kv[0]))
        for rank,(tool,data) in enumerate(ranked,1):
            count=data.get('count',0);pct=count/stats['base_total'] if stats['base_total'] else 0
            numbers=data.get('numbers',[]);sh.append([self.name,device,rank,tool,count,stats['base_total'],pct,';'.join(map(str,numbers)),''])
            sh.cell(row,7).number_format='0.0%';sh.row_dimensions[row].height=110
            # One representative image for every NG tool, based on its first original image number.
            lane=self.l1 if side=='x' else self.l2
            p=None
            for no in numbers:
                if 1<=no<=len(lane.items) and lane.items[no-1]:
                    pics=lane.items[no-1].get('pics') or {}
                    p=next((v for _,v in sorted(pics.items()) if v and os.path.isfile(v)),None)
                    if p:break
            bio=_xlsx_safe_image(p,360,130) if p else None
            if bio:
                pic=XLImage(bio);pic.anchor=f'I{row}';sh.add_image(pic)
            row+=1
    for col,w in {'A':12,'B':12,'C':8,'D':48,'E':14,'F':16,'G':12,'H':45,'I':52}.items():sh.column_dimensions[col].width=w
    sh.freeze_panes='A2';sh.auto_filter.ref=f'A1:I{max(1,row-1)}'

    # Every NG tool receives one complete comparison set: 4 images from each device.
    detail=wb.create_sheet('NGツール画像対照');detail.sheet_view.showGridLines=False
    detail.merge_cells('A1:H1');detail['A1']='NGツール別 画像対照（各ツール1サンプル・計8画像）';detail['A1'].font=Font(size=15,bold=True,color=white);detail['A1'].fill=PatternFill('solid',fgColor=dark);detail['A1'].alignment=Alignment(horizontal='center')
    detail_row=3;processed=set()
    for sample in self.samples:
        if not sample.get('valid') or sample.get('excluded'):continue
        x,y=sample.get('x'),sample.get('y')
        combined=[]
        if x:combined.extend(x.get('new',{}).get('tools',[]) or [])
        if y:combined.extend(y.get('new',{}).get('tools',[]) or [])
        for tool in combined:
            tool=str(tool).strip()
            if not tool or tool in processed:continue
            processed.add(tool)
            detail.merge_cells(start_row=detail_row,start_column=1,end_row=detail_row,end_column=8)
            detail.cell(detail_row,1,f'NGツール：{tool}    位置：{sample.get("no")}    装置1={sample.get("j1","")} / 装置2={sample.get("j2","")}')
            detail.cell(detail_row,1).font=Font(bold=True,color=white);detail.cell(detail_row,1).fill=PatternFill('solid',fgColor=dark)
            pics1=(x.get('pics') or {}) if x else {};pics2=(y.get('pics') or {}) if y else {}
            for device_index,pics in ((0,pics1),(1,pics2)):
                label_row=detail_row+1+device_index*6;image_row=label_row+1
                for image_no in range(1,5):
                    col=1+(image_no-1)*2
                    detail.cell(label_row,col,f'装置{device_index+1} 画像{image_no}').font=Font(bold=True)
                    path=pics.get(image_no);bio=_xlsx_safe_image(path,330,150) if path else None
                    detail.merge_cells(start_row=image_row,start_column=col,end_row=image_row+3,end_column=col+1)
                    if bio:
                        pic=XLImage(bio);pic.anchor=f'{get_column_letter(col)}{image_row}';detail.add_image(pic)
                    else:detail.cell(image_row,col,'画像なし').alignment=Alignment(horizontal='center',vertical='center')
                    for rr in range(image_row,image_row+4):detail.row_dimensions[rr].height=42
            detail_row+=14
    for c in range(1,9):detail.column_dimensions[get_column_letter(c)].width=21

    wb.save(path);messagebox.showinfo('完了',f'Excelレポートを保存しました。\n{path}')

Review.export=export_review_xlsx




# ============================================================
# 固定フォルダー方式の基準設定・欠損位置設定
# ============================================================
_FIXED_FOLDER_PREFS = 'PLA_PLB_fixed_folders.json'
_BASE_CONFIG_NAME = 'PLA_PLB_base_config.json'
_POSITION_CONFIG_NAME = 'PLA_PLB_position_config.json'


def _fixed_prefs_path():
    return Path(__file__).resolve().parent / _FIXED_FOLDER_PREFS


def _load_fixed_folder_prefs():
    path=_fixed_prefs_path()
    if not path.is_file():
        return {'base_folder':'','position_folder':''}
    try:
        data=json.loads(path.read_text(encoding='utf-8-sig'))
        return {
            'base_folder':str(data.get('base_folder','') or ''),
            'position_folder':str(data.get('position_folder','') or ''),
        }
    except Exception:
        return {'base_folder':'','position_folder':''}


def _save_fixed_folder_prefs(data):
    _fixed_prefs_path().write_text(
        json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8'
    )


def _base_config_path(app):
    folder=app.fixed_folders.get('base_folder','')
    return Path(folder)/_BASE_CONFIG_NAME if folder else None


def _position_config_path(app):
    folder=app.fixed_folders.get('position_folder','')
    return Path(folder)/_POSITION_CONFIG_NAME if folder else None


def _ensure_fixed_folder(app, kind):
    key='base_folder' if kind=='base' else 'position_folder'
    current=app.fixed_folders.get(key,'')
    if current and Path(current).is_dir():
        return Path(current)
    title='基準設定フォルダーを選択' if kind=='base' else '欠損位置設定フォルダーを選択'
    selected=filedialog.askdirectory(title=title)
    if not selected:
        return None
    app.fixed_folders[key]=selected
    _save_fixed_folder_prefs(app.fixed_folders)
    app._update_fixed_folder_labels()
    return Path(selected)


def _change_fixed_folder(app, kind):
    key='base_folder' if kind=='base' else 'position_folder'
    title='基準設定フォルダーを変更' if kind=='base' else '欠損位置設定フォルダーを変更'
    selected=filedialog.askdirectory(title=title,initialdir=app.fixed_folders.get(key,'') or None)
    if not selected:return
    app.fixed_folders[key]=selected
    _save_fixed_folder_prefs(app.fixed_folders)
    app._update_fixed_folder_labels()
    config=Path(selected)/(_BASE_CONFIG_NAME if kind=='base' else _POSITION_CONFIG_NAME)
    if config.is_file() and messagebox.askyesno('確認',f'設定ファイルが見つかりました。今すぐ読み込みますか？\n{config}'):
        app.load_fixed_base_config(False) if kind=='base' else app.load_fixed_position_config(False)


def _save_fixed_base_config(app):
    folder=_ensure_fixed_folder(app,'base')
    if not folder:return
    path=folder/_BASE_CONFIG_NAME
    data={'version':4,'created':time.strftime('%Y-%m-%d %H:%M:%S'),'layout':'snake_20_columns','lanes':{}}
    for key,lane in app.lanes.items():
        editor=app.editors[key]
        data['lanes'][key]={
            'name':lane.name,
            'old_csv':editor.ov.get().strip(),
            'photo_folder':editor.pv.get().strip(),
            'blank_positions':sorted(lane.blanks),
            'reversed_rows':[r+1 for r in sorted(lane.rev)],
            'record_count':len(lane.old['records']) if lane.old else 0,
        }
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    app._update_fixed_folder_labels()
    messagebox.showinfo('保存完了',f'基準設定を保存しました。\n{path}')


def _save_fixed_position_config(app):
    folder=_ensure_fixed_folder(app,'position')
    if not folder:return
    path=folder/_POSITION_CONFIG_NAME
    data={'version':4,'created':time.strftime('%Y-%m-%d %H:%M:%S'),'layout':'snake_20_columns','lanes':{}}
    for key,lane in app.lanes.items():
        data['lanes'][key]={
            'name':lane.name,
            'blank_positions':sorted(lane.blanks),
            'reversed_rows':[r+1 for r in sorted(lane.rev)],
            'record_count':len(lane.items) if lane.items else (len(lane.old['records']) if lane.old else 0),
        }
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    app._update_fixed_folder_labels()
    messagebox.showinfo('保存完了',f'欠損位置・反転行設定を保存しました。\n{path}')


def _load_fixed_base_config(app, show_message=True):
    path=_base_config_path(app)
    if not path or not path.is_file():
        if show_message:
            folder=_ensure_fixed_folder(app,'base')
            if not folder:return False
            path=folder/_BASE_CONFIG_NAME
            if not path.is_file():
                messagebox.showwarning('確認',f'基準設定ファイルがありません。\n先に「基準設定を保存」を実行してください。\n{path}')
                return False
        else:return False
    errors=[];loaded=[]
    try:
        data=json.loads(path.read_text(encoding='utf-8-sig'))
        if data.get('layout') not in (None,'snake_20_columns'):
            raise ValueError('20列蛇行配列の設定ファイルではありません。')
        for key,lane in app.lanes.items():
            cfg=data.get('lanes',{}).get(key)
            if not cfg:continue
            editor=app.editors[key]
            editor.ov.set(cfg.get('old_csv',''));editor.pv.set(cfg.get('photo_folder',''))
            lane.blanks={int(x) for x in cfg.get('blank_positions',[]) if 1<=int(x)<=500}
            lane.rev={int(x)-1 for x in cfg.get('reversed_rows',[]) if 1<=int(x)<=25}
            editor.sync_reverse_vars()
            try:
                editor.load_old_and_photos_only();editor.refresh();loaded.append(lane.name)
            except Exception as exc:errors.append(f'{lane.name}: {exc}')
        app.changed();app._update_fixed_folder_labels()
        if show_message:
            message='基準設定を読み込みました。\n'+'\n'.join(loaded)
            if errors:message+='\n\n未読込：\n'+'\n'.join(errors)
            messagebox.showwarning('読込結果',message) if errors else messagebox.showinfo('読込完了',message)
        return True
    except Exception as exc:
        if show_message:messagebox.showerror('エラー',str(exc))
        return False


def _load_fixed_position_config(app, show_message=True):
    path=_position_config_path(app)
    if not path or not path.is_file():
        if show_message:
            folder=_ensure_fixed_folder(app,'position')
            if not folder:return False
            path=folder/_POSITION_CONFIG_NAME
            if not path.is_file():
                messagebox.showwarning('確認',f'欠損位置設定ファイルがありません。\n先に「欠損位置設定を保存」を実行してください。\n{path}')
                return False
        else:return False
    errors=[]
    try:
        data=json.loads(path.read_text(encoding='utf-8-sig'))
        for key,lane in app.lanes.items():
            cfg=data.get('lanes',{}).get(key)
            if not cfg:continue
            blanks={int(x) for x in cfg.get('blank_positions',[]) if 1<=int(x)<=500}
            reversed_rows={int(x)-1 for x in cfg.get('reversed_rows',[]) if 1<=int(x)<=25}
            if lane.items and len(blanks)!=lane.need:
                errors.append(f'{lane.name}: 保存済み欠損数={len(blanks)}、現在必要={lane.need}')
                continue
            lane.blanks=blanks;lane.rev=reversed_rows
            editor=app.editors[key];editor.sync_reverse_vars();editor.refresh()
        app.changed();app._update_fixed_folder_labels()
        if show_message:
            if errors:messagebox.showwarning('読込結果','一部の設定を適用できませんでした。\n'+'\n'.join(errors))
            else:messagebox.showinfo('読込完了',f'欠損位置・反転行設定を読み込みました。\n{path}')
        return not errors
    except Exception as exc:
        if show_message:messagebox.showerror('エラー',str(exc))
        return False


def _update_fixed_folder_labels(app):
    base=app.fixed_folders.get('base_folder','') or '未設定'
    position=app.fixed_folders.get('position_folder','') or '未設定'
    app.base_folder_var.set(f'基準設定：{base}')
    app.position_folder_var.set(f'欠損位置設定：{position}')


def _install_fixed_folder_ui(app):
    app.fixed_folders=_load_fixed_folder_prefs()
    app.base_folder_var=tk.StringVar();app.position_folder_var=tk.StringVar()
    bar=ttk.LabelFrame(app,text='固定設定フォルダー',padding=(6,4))
    bar.pack(fill='x',padx=5,pady=(2,4),before=app.nb)
    row1=ttk.Frame(bar);row1.pack(fill='x')
    ttk.Label(row1,textvariable=app.base_folder_var).pack(side='left',fill='x',expand=True)
    ttk.Button(row1,text='基準設定を読込',command=lambda:app.load_fixed_base_config(True)).pack(side='right',padx=2)
    ttk.Button(row1,text='基準設定を保存',command=app.save_fixed_base_config).pack(side='right',padx=2)
    ttk.Button(row1,text='フォルダー変更',command=lambda:app.change_fixed_folder('base')).pack(side='right',padx=2)
    row2=ttk.Frame(bar);row2.pack(fill='x',pady=(3,0))
    ttk.Label(row2,textvariable=app.position_folder_var).pack(side='left',fill='x',expand=True)
    ttk.Button(row2,text='欠損位置設定を読込',command=lambda:app.load_fixed_position_config(True)).pack(side='right',padx=2)
    ttk.Button(row2,text='欠損位置設定を保存',command=app.save_fixed_position_config).pack(side='right',padx=2)
    ttk.Button(row2,text='フォルダー変更',command=lambda:app.change_fixed_folder('position')).pack(side='right',padx=2)
    app._update_fixed_folder_labels()
    # 起動時は確認ダイアログを出さず、設定済みファイルを自動読込。
    # 固定設定はボタン操作時に読み込み、起動時には全ページを強制生成しない。


App._update_fixed_folder_labels=_update_fixed_folder_labels
App.change_fixed_folder=_change_fixed_folder
App.save_fixed_base_config=_save_fixed_base_config
App.save_fixed_position_config=_save_fixed_position_config
App.load_fixed_base_config=_load_fixed_base_config
App.load_fixed_position_config=_load_fixed_position_config

_App_init_before_fixed_folders=App.__init__
def _App_init_with_fixed_folders(self,*args,**kwargs):
    _App_init_before_fixed_folders(self,*args,**kwargs)
    _install_fixed_folder_ui(self)
App.__init__=_App_init_with_fixed_folders




# ============================================================
# 安定版・バックグラウンドExcel出力（進捗表示付き）
# ============================================================
def _report_image_bytes(path,max_w=300,max_h=135):
    from io import BytesIO
    if not path or not os.path.isfile(path) or Image is None:return None
    try:
        with Image.open(path) as src:
            try:src.draft('RGB',(max_w,max_h))
            except Exception:pass
            im=src.convert('RGB');im.thumbnail((max_w,max_h))
            bio=BytesIO();im.save(bio,'JPEG',quality=72,optimize=True);bio.seek(0);return bio
    except Exception:return None


def _export_report_worker(review,path,progress_callback,done_callback):
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font,PatternFill,Alignment,Border,Side
        from openpyxl.drawing.image import Image as XLImage
        from openpyxl.utils import get_column_letter
        samples=list(review.samples);stats=review.collect_ng_tool_statistics();device1=review.app.device_name(1) or '装置1';device2=review.app.device_name(2) or '装置2';target_rate=review.app.target_rate();gray_limit=review.app.gray_image_limit;dirt_limit=review.app.dirt_image_limit;ng_limit=review.app.ng_tool_image_limit
        dark='1F4E78';white='FFFFFF';orange='F4B183';gray='D9E1F2';red='F4CCCC';green='E2F0D9'
        wb=Workbook();ws=wb.active;ws.title='検査結果一覧';ws.sheet_view.showGridLines=False

        # 集計サマリー：色数を抑え、主要指標だけを強調する表示用ダッシュボード。
        summary=wb.create_sheet('集計サマリー',0);summary.sheet_view.showGridLines=False
        all_valid=[x for x in samples if x.get('valid')]
        transport=[x for x in all_valid if x.get('transport_dirt') or x.get('excluded')]
        after_transport=[x for x in all_valid if not x.get('excluded',False)]
        gray_rows=[x for x in after_transport if x.get('manual')=='GRAY']
        final_rows=[x for x in after_transport if x.get('manual')!='GRAY']
        raw_match=sum(bool(x.get('same')) for x in all_valid);raw_mismatch=len(all_valid)-raw_match
        transport_match=sum(bool(x.get('same')) for x in after_transport);transport_mismatch=len(after_transport)-transport_match
        final_match=sum(bool(x.get('same')) for x in final_rows);final_mismatch=len(final_rows)-final_match
        def summary_ratio(n,d):return n/d if d else 0
        navy='17365D';blue='2F75B5';white='FFFFFF';text='1F1F1F';muted='666666';line='D9E2F3';soft='F3F6F9';soft_blue='EAF2F8';soft_orange='FFF2CC';soft_red='FCE4D6';green='548235';red='C00000';orange='C65911'
        medium=Side(style='medium',color=navy);thin=Side(style='thin',color=line)
        summary.merge_cells('A1:J2');summary['A1']=f'{review.name}  検査結果ダッシュボード  {device1} vs {device2}';summary['A1'].font=Font(size=22,bold=True,color=white);summary['A1'].fill=PatternFill('solid',fgColor=navy);summary['A1'].alignment=Alignment(horizontal='center',vertical='center')
        summary.merge_cells('A3:J3');summary['A3']=f'出力日時：{time.strftime("%Y/%m/%d %H:%M:%S")}    比較対象：{device1} vs {device2}';summary['A3'].font=Font(size=10,color=muted);summary['A3'].alignment=Alignment(horizontal='right')

        # KPIカード：通常値は同じ青、最終一致率だけ緑、不一致率だけ赤。
        final_rate=summary_ratio(final_match,len(final_rows));gap=final_rate-target_rate;achieved=final_rate>=target_rate
        cards=[
            ('両装置有効数',f'{len(all_valid):,} 件',blue),
            ('最終集計対象数',f'{len(final_rows):,} 件',blue),
            ('目標一致率',f'{target_rate:.2%}',navy),
            ('最終一致率',f'{final_rate:.2%}',green if achieved else red),
            ('目標差 / 判定',f'{gap:+.2%}  '+('達成' if achieved else '未達'),green if achieved else red),
        ]
        for (title,value,color),cell_ref in zip(cards,['A5','C5','E5','G5','I5']):
            col=summary[cell_ref].column;summary.merge_cells(start_row=5,start_column=col,end_row=7,end_column=col+1)
            cell=summary[cell_ref];cell.value=f'{title}\n{value}';cell.font=Font(size=13,bold=True,color=white);cell.fill=PatternFill('solid',fgColor=color);cell.alignment=Alignment(horizontal='center',vertical='center',wrap_text=True)

        def section_title(row,title):
            summary.merge_cells(start_row=row,start_column=1,end_row=row,end_column=8)
            c=summary.cell(row,1,title);c.font=Font(size=12,bold=True,color=white);c.fill=PatternFill('solid',fgColor=navy);c.alignment=Alignment(horizontal='left',vertical='center');summary.row_dimensions[row].height=24
        def table_header(row,labels):
            for col,label in enumerate(labels,1):
                c=summary.cell(row,col,label);c.font=Font(bold=True,color=text);c.fill=PatternFill('solid',fgColor='D9E2F3');c.alignment=Alignment(horizontal='center',vertical='center');c.border=Border(bottom=medium)
        def neutral_row(row,alternate=False):
            color=soft if alternate else white
            for col in range(1,9):
                c=summary.cell(row,col);c.fill=PatternFill('solid',fgColor=color);c.border=Border(bottom=thin);c.alignment=Alignment(vertical='center',wrap_text=True)

        section_title(9,'1. 全体結果（除外前）')
        table_header(10,['項目','件数','比率','','項目','件数','比率','判定基準'])
        overall=[
            ('全位置数',len(samples),'','両装置有効数',len(all_valid),'','両装置にOK/NG判定あり'),
            ('一致',raw_match,summary_ratio(raw_match,len(all_valid)),'不一致',raw_mismatch,summary_ratio(raw_mismatch,len(all_valid)),'OK/NG または NG/OK'),
            ('OK / OK',sum(x.get('j1')=='OK' and x.get('j2')=='OK' for x in all_valid),'','NG / NG',sum(x.get('j1')=='NG' and x.get('j2')=='NG' for x in all_valid),'','同一判定'),
        ]
        for row,data in enumerate(overall,11):
            ll,ln,lp,rl,rn,rp,note=data;vals=[ll,ln,lp,'',rl,rn,rp,note]
            for col,value in enumerate(vals,1):summary.cell(row,col,value)
            for col in (3,7):
                if isinstance(summary.cell(row,col).value,float):summary.cell(row,col).number_format='0.00%'
            neutral_row(row,row%2==0);summary.cell(row,4).fill=PatternFill('solid',fgColor=white)
        summary.cell(12,5).font=Font(bold=True,color=red);summary.cell(12,6).font=Font(bold=True,color=red);summary.cell(12,7).font=Font(bold=True,color=red)

        section_title(15,'2. 除外項目')
        table_header(16,['除外区分','件数','構成比','除外後母数','除外後不一致数','除外後不一致率','','定義'])
        exclusions=[
            ('搬送汚れ',len(transport),summary_ratio(len(transport),len(all_valid)),len(after_transport),transport_mismatch,summary_ratio(transport_mismatch,len(after_transport)),'',f'{device1}=OK、{device2}=NG'),
            ('GRAY',len(gray_rows),summary_ratio(len(gray_rows),len(after_transport)),len(final_rows),final_mismatch,summary_ratio(final_mismatch,len(final_rows)),'','自動GRAY・人判定GRAY'),
        ]
        for row,data in enumerate(exclusions,17):
            for col,value in enumerate(data,1):summary.cell(row,col,value)
            summary.cell(row,3).number_format='0.00%';summary.cell(row,6).number_format='0.00%';neutral_row(row,row%2==0)
        # 除外項目は名称セルだけを薄いオレンジで注意喚起。
        for row in (17,18):summary.cell(row,1).fill=PatternFill('solid',fgColor=soft_orange);summary.cell(row,1).font=Font(bold=True,color=orange)

        section_title(20,'3. 最終評価（搬送汚れ・GRAY除外後）')
        table_header(21,['評価項目','件数','比率','','評価項目','件数','比率','説明'])
        final_data=[
            ('最終集計対象',len(final_rows),'',f'最終一致 / 目標 {target_rate:.2%}',final_match,final_rate,('目標達成' if achieved else f'目標未達（差 {gap:+.2%}）')),
            ('最終不一致',final_mismatch,summary_ratio(final_mismatch,len(final_rows)),f'{device1} NG / {device2} OK',sum(x.get('j1')=='NG' and x.get('j2')=='OK' and not x.get('excluded') and x.get('manual')!='GRAY' for x in all_valid),'','通常の不一致'),
        ]
        for row,data in enumerate(final_data,22):
            ll,ln,lp,rl,rn,rp,note=data;vals=[ll,ln,lp,'',rl,rn,rp,note]
            for col,value in enumerate(vals,1):summary.cell(row,col,value)
            for col in (3,7):
                if isinstance(summary.cell(row,col).value,float):summary.cell(row,col).number_format='0.00%'
            neutral_row(row,row%2==0);summary.cell(row,4).fill=PatternFill('solid',fgColor=white)
        # 最重要値だけ文字色と太字で強調。
        for col in (5,6,7):summary.cell(22,col).font=Font(size=12,bold=True,color=green)
        for col in (1,2,3):summary.cell(23,col).font=Font(size=12,bold=True,color=red)

        section_title(25,'4. 判定組合せ内訳')
        table_header(26,['判定組合せ','件数','構成比','','判定組合せ','件数','構成比','分類'])
        combos=[
            (f'{device1} OK / {device2} OK',sum(x.get('j1')=='OK' and x.get('j2')=='OK' for x in all_valid),summary_ratio(sum(x.get('j1')=='OK' and x.get('j2')=='OK' for x in all_valid),len(all_valid)),f'{device1} NG / {device2} NG',sum(x.get('j1')=='NG' and x.get('j2')=='NG' for x in all_valid),summary_ratio(sum(x.get('j1')=='NG' and x.get('j2')=='NG' for x in all_valid),len(all_valid)),'一致'),
            (f'{device1} OK / {device2} NG',sum(x.get('j1')=='OK' and x.get('j2')=='NG' for x in all_valid),summary_ratio(sum(x.get('j1')=='OK' and x.get('j2')=='NG' for x in all_valid),len(all_valid)),f'{device1} NG / {device2} OK',sum(x.get('j1')=='NG' and x.get('j2')=='OK' for x in all_valid),summary_ratio(sum(x.get('j1')=='NG' and x.get('j2')=='OK' for x in all_valid),len(all_valid)),'搬送汚れ / 通常不一致'),
        ]
        for row,data in enumerate(combos,27):
            ll,ln,lp,rl,rn,rp,note=data;vals=[ll,ln,lp,'',rl,rn,rp,note]
            for col,value in enumerate(vals,1):summary.cell(row,col,value)
            summary.cell(row,3).number_format='0.00%';summary.cell(row,7).number_format='0.00%';neutral_row(row,row%2==0);summary.cell(row,4).fill=PatternFill('solid',fgColor=white)

        summary.merge_cells('A31:J32');summary['A31']='最終一致率・最終不一致率は、搬送汚れおよびGRAYを除外した後のサンプルを母数として算出しています。';summary['A31'].font=Font(size=10,italic=True,color=muted);summary['A31'].alignment=Alignment(wrap_text=True,vertical='center')
        for col,width in {'A':27,'B':13,'C':14,'D':3,'E':29,'F':13,'G':14,'H':39,'I':18,'J':18}.items():summary.column_dimensions[col].width=width
        for row in range(1,33):summary.row_dimensions[row].height=max(summary.row_dimensions[row].height or 15,20)
        summary.row_dimensions[1].height=30;summary.row_dimensions[5].height=32;summary.freeze_panes='A9'
        summary.sheet_properties.pageSetUpPr.fitToPage=True;summary.page_setup.fitToWidth=1;summary.page_setup.fitToHeight=1;summary.page_setup.orientation='landscape';summary.print_area='A1:J32'
        ws.merge_cells('A1:N1');ws['A1']=f'{review.name} 検査結果レポート  {device1} vs {device2}';ws['A1'].font=Font(size=16,bold=True,color=white);ws['A1'].fill=PatternFill('solid',fgColor=dark);ws['A1'].alignment=Alignment(horizontal='center')
        headers=['位置','行','列',f'{device1}画像時刻',f'{device1}判定',f'{device2}画像時刻',f'{device2}判定','人判定','一致','分類','統計除外',f'{device1} NGツール',f'{device2} NGツール','備考']
        for c,h in enumerate(headers,1):
            cell=ws.cell(3,c,h);cell.font=Font(bold=True,color=white);cell.fill=PatternFill('solid',fgColor=dark);cell.alignment=Alignment(horizontal='center')
        for idx,sample in enumerate(samples,4):
            x,y=sample.get('x'),sample.get('y');cat='搬送汚れ' if sample.get('transport_dirt') else ('GRAY' if sample.get('manual')=='GRAY' else ('NG不一致' if sample.get('valid') and not sample.get('same') else ''))
            vals=[sample.get('no'),(sample.get('no',1)-1)//20+1,pallet_physical_column(sample.get('no',1)),x['old']['ts'] if x else '',sample.get('j1',''),y['old']['ts'] if y else '',sample.get('j2',''),sample.get('manual',''),'○' if sample.get('same') else '',cat,'対象外' if sample.get('excluded') else '',', '.join(x['new']['tools']) if x else '',', '.join(y['new']['tools']) if y else '',sample.get('auto_gray_reason','')]
            for c,v in enumerate(vals,1):ws.cell(idx,c,v)
            if cat:
                color=orange if cat=='搬送汚れ' else (gray if cat=='GRAY' else red)
                for c in range(1,15):ws.cell(idx,c).fill=PatternFill('solid',fgColor=color)
        for i,w in enumerate([9,7,7,23,11,23,11,12,8,14,10,38,38,20],1):ws.column_dimensions[get_column_letter(i)].width=w
        ws.freeze_panes='A4';ws.auto_filter.ref=f'A3:N{len(samples)+3}'
        progress_callback(8,'検査結果一覧を作成しました')

        gray_samples=[x for x in samples if x.get('manual')=='GRAY'][:gray_limit]
        dirt_samples=[x for x in samples if x.get('transport_dirt') or x.get('manual')=='搬送汚れ'][:dirt_limit]
        # NGツールごとに該当サンプルを集約し、設定された上限まで出力する。
        candidate_samples={}
        for sample in samples:
            if not sample.get('valid') or sample.get('excluded'):continue
            names=[]
            for side in ('x','y'):
                item=sample.get(side)
                names.extend(item.get('new',{}).get('tools',[]) if item else [])
            for tool in dict.fromkeys(str(x).strip() for x in names if str(x).strip()):
                if not is_aggregate_judgement_tool(tool):
                    candidate_samples.setdefault(tool,[]).append(sample)

        # 優先順位: 両装置NG > 片側NG/片側OK > その他。
        # 同じCSV行・画像セットは、別ツールで既に採用済みなら可能な限り避ける。
        used_sample_keys=set();tools=[]
        def report_sample_key(sample):
            x,y=sample.get('x'),sample.get('y')
            return ((x.get('old',{}).get('ts','') if x else ''),
                    (y.get('old',{}).get('ts','') if y else ''),sample.get('no'))
        def priority(sample,tool):
            x,y=sample.get('x'),sample.get('y')
            d1=set(x.get('new',{}).get('tools',[]) or []) if x else set()
            d2=set(y.get('new',{}).get('tools',[]) or []) if y else set()
            # 対象ツールそのものが両装置でNGのサンプルを最優先。
            if tool in d1 and tool in d2:return 0
            # 次に対象ツールが片側だけでNGのサンプル。
            if tool in d1 or tool in d2:return 1
            return 2
        ordered_tools=sorted(candidate_samples.items(),key=lambda kv:(-len(kv[1]),kv[0]))
        for tool,candidates in ordered_tools:
            candidates=sorted(candidates,key=lambda sm:(priority(sm,tool),sm.get('no',999999)))
            unique=[sm for sm in candidates if report_sample_key(sm) not in used_sample_keys]
            repeated=[sm for sm in candidates if report_sample_key(sm) in used_sample_keys]
            selected=(unique+repeated)[:ng_limit]
            for sm in selected:used_sample_keys.add(report_sample_key(sm))
            if selected:tools.append((tool,selected))
        total_ng_groups=sum(len(group) for _,group in tools)
        total_images=(len(gray_samples)+len(dirt_samples)+total_ng_groups)*8
        completed=0

        def add_eight_sheet(sheet,title,sample,row,focus_tool=None):
            nonlocal completed
            x,y=sample.get('x'),sample.get('y');sheet.merge_cells(start_row=row,start_column=1,end_row=row,end_column=8)
            sheet.cell(row,1,title);sheet.cell(row,1).font=Font(bold=True,color=white);sheet.cell(row,1).fill=PatternFill('solid',fgColor=dark)
            for device,device_label,item,pics in ((1,device1,x,(x.get('pics') or {}) if x else {}),(2,device2,y,(y.get('pics') or {}) if y else {})):
                label_row=row+1+(device-1)*6;image_row=label_row+1
                new_record=item.get('new',{}) if item else {}
                per_image=new_record.get('image_tools',{}) or {}
                common_tools=new_record.get('common_tools',[]) or []
                for no in range(1,5):
                    col=1+(no-1)*2
                    image_errors=list(per_image.get(no,[]) or [])
                    if focus_tool:
                        # NGツール画像対照では、現在確認しているツールだけを該当画像に表示する。
                        # 他ツールや共通NGは表示しない。
                        error_text=('NG: '+focus_tool) if focus_tool in image_errors else ''
                    else:
                        error_parts=[]
                        if image_errors:error_parts.append('NG: '+', '.join(image_errors))
                        if common_tools:error_parts.append('共通NG: '+', '.join(common_tools))
                        error_text=' / '.join(error_parts)
                    if len(error_text)>72:error_text=error_text[:69].rstrip('、, /_')+'...'
                    label=f'{device_label} 画像{no}' + (f'\n{error_text}' if error_text else '\nNGなし')
                    sheet.merge_cells(start_row=label_row,start_column=col,end_row=label_row,end_column=col+1)
                    label_cell=sheet.cell(label_row,col,label)
                    label_cell.font=Font(bold=True,color='C00000' if error_text else '1F1F1F',size=9)
                    label_cell.fill=PatternFill('solid',fgColor='FCE4D6' if error_text else 'F3F6F9')
                    label_cell.alignment=Alignment(horizontal='left',vertical='center',wrap_text=True)
                    sheet.row_dimensions[label_row].height=34
                    sheet.merge_cells(start_row=image_row,start_column=col,end_row=image_row+3,end_column=col+1)
                    bio=_report_image_bytes(pics.get(no))
                    if bio:
                        pic=XLImage(bio);pic.anchor=f'{get_column_letter(col)}{image_row}';sheet.add_image(pic)
                    else:sheet.cell(image_row,col,'画像なし').alignment=Alignment(horizontal='center',vertical='center')
                    for rr in range(image_row,image_row+4):sheet.row_dimensions[rr].height=38
                    completed+=1
                    pct=8+int(82*completed/max(1,total_images));progress_callback(pct,f'画像を処理中：{completed}/{total_images}')
            return row+14

        for sheet_name,group in (('GRAY',gray_samples),('搬送汚れ',dirt_samples)):
            sh=wb.create_sheet(sheet_name);sh.sheet_view.showGridLines=False;row=1
            for sample in group:
                row=add_eight_sheet(sh,f"{sheet_name}  位置 {sample.get('no')}  {device1}={sample.get('j1','')} / {device2}={sample.get('j2','')}",sample,row)
            for c in range(1,9):sh.column_dimensions[get_column_letter(c)].width=20

        # NGツール目次：検索・フィルター・ハイパーリンクで各画像対照へ即時移動。
        toc=wb.create_sheet('NGツール目次');toc.sheet_view.showGridLines=False
        toc.merge_cells('A1:G2');toc['A1']=f'{review.name}  NGツール画像対照 目次  {device1} vs {device2}';toc['A1'].font=Font(size=18,bold=True,color=white);toc['A1'].fill=PatternFill('solid',fgColor=dark);toc['A1'].alignment=Alignment(horizontal='center',vertical='center')
        toc.merge_cells('A3:G3');toc['A3']=f'各NGツール最大 {ng_limit} 組。両装置NGを優先し、次に片側NGを選びます。画像セットの重複は可能な限り避けます。フィルター後、「画像対照へ移動」をクリックしてください。';toc['A3'].font=Font(size=10,color='666666')
        toc_headers=['No.','NGツール','代表位置',f'{device1}判定',f'{device2}判定','該当装置','画像対照へ移動']
        for col,label in enumerate(toc_headers,1):
            cell=toc.cell(5,col,label);cell.font=Font(bold=True,color=white);cell.fill=PatternFill('solid',fgColor='2F75B5');cell.alignment=Alignment(horizontal='center',vertical='center')

        detail=wb.create_sheet('NGツール画像対照');detail.sheet_view.showGridLines=False;row=1
        detail.merge_cells('A1:H2');detail['A1']=f'{review.name}  NGツール画像対照  {device1} vs {device2}';detail['A1'].font=Font(size=18,bold=True,color=white);detail['A1'].fill=PatternFill('solid',fgColor=dark);detail['A1'].alignment=Alignment(horizontal='center',vertical='center')
        detail['A3']='目次へ戻る';detail['A3'].hyperlink="#'NGツール目次'!A1";detail['A3'].style='Hyperlink'
        row=5
        for tool_index,(tool,group_samples) in enumerate(tools,1):
            target_row=row
            representative=group_samples[0]
            x,y=representative.get('x'),representative.get('y')
            d1_tools=set(x.get('new',{}).get('tools',[]) or []) if x else set()
            d2_tools=set(y.get('new',{}).get('tools',[]) or []) if y else set()
            devices=f'{device1}・{device2}' if tool in d1_tools and tool in d2_tools else (device1 if tool in d1_tools else device2)
            toc_row=5+tool_index
            positions=', '.join(str(sample.get('no')) for sample in group_samples)
            toc.cell(toc_row,1,tool_index);toc.cell(toc_row,2,tool);toc.cell(toc_row,3,positions);toc.cell(toc_row,4,representative.get('j1',''));toc.cell(toc_row,5,representative.get('j2',''));toc.cell(toc_row,6,f'{devices} / {len(group_samples)}組')
            link=toc.cell(toc_row,7,'画像対照を表示');link.hyperlink=f"#'NGツール画像対照'!A{target_row}";link.style='Hyperlink';link.alignment=Alignment(horizontal='center')
            fill='E2F0D9' if tool_index%2 else 'D9EAF7'
            for col in range(1,8):toc.cell(toc_row,col).fill=PatternFill('solid',fgColor=fill);toc.cell(toc_row,col).alignment=Alignment(vertical='center',wrap_text=True)
            for group_index,sample in enumerate(group_samples,1):
                row=add_eight_sheet(detail,f'NGツール：{tool}  グループ {group_index}/{len(group_samples)}  位置 {sample.get("no")}',sample,row,focus_tool=tool)
            # target_row+1 のH列は画像4見出しの結合セル(G:H)に含まれるため書込不可。
            # 各ツール画像ブロック末尾の未結合行へ「目次へ戻る」を配置する。
            back_cell=detail.cell(row-1,8,'目次へ戻る');back_cell.hyperlink="#'NGツール目次'!A1";back_cell.style='Hyperlink';back_cell.alignment=Alignment(horizontal='right')
        toc.auto_filter.ref=f'A5:G{max(5,5+len(tools))}';toc.freeze_panes='A6'
        for col,width in {'A':7,'B':58,'C':12,'D':13,'E':13,'F':16,'G':20}.items():toc.column_dimensions[col].width=width
        toc.sheet_properties.pageSetUpPr.fitToPage=True;toc.page_setup.fitToWidth=1;toc.page_setup.fitToHeight=0;toc.page_setup.orientation='landscape'
        for c in range(1,9):detail.column_dimensions[get_column_letter(c)].width=20
        detail.freeze_panes='A5'

        # ------------------------------------------------------------
        # NGツール統計。装置1は淡青、装置2は淡緑で背景を分ける。
        # ------------------------------------------------------------
        device1_fill='DDEBF7'
        device2_fill='E2F0D9'
        sh=wb.create_sheet('NGツール統計')
        sh.append(['装置','順位','NGツール','NG数','対象数','比率','元画像番号'])
        for cell in sh[1]:
            cell.font=Font(bold=True,color=white);cell.fill=PatternFill('solid',fgColor=dark)
            cell.alignment=Alignment(horizontal='center',vertical='center')
        ng_row=2
        for device,key,fill_color in ((device1,'d1_base',device1_fill),(device2,'d2_base',device2_fill)):
            ranked=sorted(stats.get(key,{}).items(),key=lambda kv:(-kv[1].get('count',0),kv[0]))
            for rank,(tool,data) in enumerate(ranked,1):
                count=data.get('count',0);ratio=count/stats['base_total'] if stats['base_total'] else 0
                sh.append([device,rank,tool,count,stats['base_total'],ratio,';'.join(map(str,data.get('numbers',[])))])
                for col in range(1,8):
                    sh.cell(ng_row,col).fill=PatternFill('solid',fgColor=fill_color)
                    sh.cell(ng_row,col).alignment=Alignment(vertical='center',wrap_text=(col in (3,7)))
                sh.cell(ng_row,6).number_format='0.0%'
                ng_row+=1
        for col,w in {'A':14,'B':8,'C':55,'D':12,'E':12,'F':12,'G':70}.items():sh.column_dimensions[col].width=w
        sh.freeze_panes='A2';sh.auto_filter.ref=f'A1:G{max(1,sh.max_row)}'
        sh.sheet_properties.pageSetUpPr.fitToPage=True;sh.page_setup.fitToWidth=1;sh.page_setup.fitToHeight=0;sh.page_setup.orientation='landscape'

        # ------------------------------------------------------------
        # GRAY / 搬送汚れ別のNGツール分析。
        # 比率は「当該分類のサンプル数」を分母とし、同一サンプル内の同名工具は1回。
        # ------------------------------------------------------------
        def category_tool_rows(category_samples, side):
            counter={};number_map={}
            for sample in category_samples:
                item=sample.get(side)
                if not item:continue
                names=set(str(name).strip() for name in (item.get('new',{}).get('tools',[]) or []) if str(name).strip())
                names={name for name in names if not is_aggregate_judgement_tool(name)}
                for name in names:
                    counter[name]=counter.get(name,0)+1
                    number_map.setdefault(name,[]).append(sample.get('no'))
            return sorted(((name,count,number_map.get(name,[])) for name,count in counter.items()),key=lambda x:(-x[1],x[0]))

        def add_category_tool_sheet(sheet_name,title,category_samples):
            cat=wb.create_sheet(sheet_name);cat.sheet_view.showGridLines=False
            cat.merge_cells('A1:G2');cat['A1']=f'{review.name}  {title}  エラーツール分析'
            cat['A1'].font=Font(size=17,bold=True,color=white);cat['A1'].fill=PatternFill('solid',fgColor=dark)
            cat['A1'].alignment=Alignment(horizontal='center',vertical='center')
            cat.merge_cells('A3:G3');cat['A3']=(
                f'{title}サンプル数：{len(category_samples)}件。比率 = 当該ツール検出サンプル数 ÷ {title}サンプル数。'
                '同一サンプル内で同じツールが複数回出ても1件として集計します。'
            )
            cat['A3'].font=Font(color='666666');cat['A3'].alignment=Alignment(wrap_text=True)
            headers=['装置','順位','エラーツール','該当数',f'{title}対象数','分類内占比','該当位置']
            for col,label in enumerate(headers,1):
                cell=cat.cell(5,col,label);cell.font=Font(bold=True,color=white);cell.fill=PatternFill('solid',fgColor=dark)
                cell.alignment=Alignment(horizontal='center',vertical='center')
            row=6
            for device,side,fill_color in ((device1,'x',device1_fill),(device2,'y',device2_fill)):
                rows=category_tool_rows(category_samples,side)
                if not rows:
                    cat.cell(row,1,device);cat.cell(row,3,'該当ツールなし')
                    for col in range(1,8):cat.cell(row,col).fill=PatternFill('solid',fgColor=fill_color)
                    row+=1;continue
                for rank,(tool,count,positions) in enumerate(rows,1):
                    ratio=count/len(category_samples) if category_samples else 0
                    values=[device,rank,tool,count,len(category_samples),ratio,';'.join(map(str,positions))]
                    for col,value in enumerate(values,1):
                        cell=cat.cell(row,col,value);cell.fill=PatternFill('solid',fgColor=fill_color)
                        cell.alignment=Alignment(vertical='center',wrap_text=(col in (3,7)))
                    cat.cell(row,6).number_format='0.0%'
                    row+=1
            for col,w in {'A':14,'B':8,'C':58,'D':12,'E':14,'F':14,'G':65}.items():cat.column_dimensions[col].width=w
            cat.freeze_panes='A6';cat.auto_filter.ref=f'A5:G{max(5,row-1)}'
            cat.sheet_properties.pageSetUpPr.fitToPage=True;cat.page_setup.fitToWidth=1;cat.page_setup.fitToHeight=0;cat.page_setup.orientation='landscape'

        gray_analysis_samples=[x for x in samples if x.get('valid') and x.get('manual')=='GRAY']
        dirt_analysis_samples=[x for x in samples if x.get('valid') and (x.get('transport_dirt') or x.get('manual')=='搬送汚れ')]
        add_category_tool_sheet('GRAYツール分析','GRAY',gray_analysis_samples)
        add_category_tool_sheet('搬送汚れツール分析','搬送汚れ',dirt_analysis_samples)

        progress_callback(92,'Excelファイルを保存しています')
        wb.save(path);progress_callback(100,'完了');done_callback(True,path)
    except Exception as exc:done_callback(False,f'{type(exc).__name__}: {exc}')


def export_review_xlsx_background(self):
    if not self.samples:messagebox.showwarning('確認','先に比較を実行してください。');return
    try:import openpyxl
    except ImportError:messagebox.showerror('エラー','Excel出力には openpyxl が必要です。\npip install openpyxl');return
    path=filedialog.asksaveasfilename(title='検査結果レポートの保存',initialfile=f'{self.name}_検査結果レポート_{time.strftime("%Y%m%d_%H%M%S")}.xlsx',defaultextension='.xlsx',filetypes=[('Excel','*.xlsx')])
    if not path:return
    win=tk.Toplevel(self.frame);win.title('Excelレポート出力');win.geometry('520x150');win.resizable(False,False);win.transient(self.frame.winfo_toplevel())
    ttk.Label(win,text='Excelレポートを作成しています。画像数によっては数分かかります。',font=('',10,'bold')).pack(pady=(18,8))
    var=tk.DoubleVar(value=0);bar=ttk.Progressbar(win,maximum=100,variable=var,length=450);bar.pack(pady=4);status=tk.StringVar(value='準備中...');ttk.Label(win,textvariable=status).pack(pady=5)
    def progress(value,text):
        try:self.frame.after(0,lambda:(var.set(value),status.set(text)))
        except Exception:pass
    def done(ok,msg):
        def finish():
            try:win.destroy()
            except Exception:pass
            if ok:messagebox.showinfo('出力完了',f'Excelレポートを保存しました。\n{msg}')
            else:messagebox.showerror('出力エラー',f'Excelレポートを作成できませんでした。\n\n{msg}')
        self.frame.after(0,finish)
    threading.Thread(target=_export_report_worker,args=(self,path,progress,done),daemon=True).start()

Review.export=export_review_xlsx_background


if __name__=='__main__':App().mainloop()
