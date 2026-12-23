# Exact V35 data engine extracted from original source (GUI independent).

import csv,os,re,time,json,shutil,io

from datetime import datetime
from pathlib import Path

CAP,NCOL,NROW=500,20,25
GENERATED_CSV_HEADER = ["InspectionSuite Machine Difference", "Image Navigation v1"]

DATE_RE=re.compile(r'^\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}:\d{3}$')

K15_RE=re.compile(r'(\d{15})')

PIC_RE=re.compile(r'[_-]([1-4])$')

PIC_EXT={'.jpg','.jpeg','.png','.bmp','.tif','.tiff','.webp','.gif'}

def pallet_position(row_index, col_index):
    if row_index % 2 == 0:
        return row_index * NCOL + col_index + 1
    return (row_index + 1) * NCOL - col_index

def pallet_physical_column(position):
    row_index = (position - 1) // NCOL
    offset = (position - 1) % NCOL
    return offset + 1 if row_index % 2 == 0 else NCOL - offset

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
    # Read from disk once. V4.1 previously read the whole CSV once for encoding
    # detection and then a second time for csv parsing, which is costly on HDDs.
    raw=Path(path).read_bytes();enc='cp932'
    encodings = ('utf-8-sig',) if raw.startswith(b'\xef\xbb\xbf') else ('cp932','utf-8-sig','shift_jis','utf-8','gb18030')
    for e in encodings:
        try:
            text=raw.decode(e);enc=e;break
        except UnicodeDecodeError:pass
    else:text=raw.decode('cp932',errors='replace')
    rows=list(csv.reader(io.StringIO(text,newline='')))
    generated = bool(rows and rows[0] == GENERATED_CSV_HEADER)
    data_rows = rows[1:] if generated else rows
    if generated and len(data_rows) != CAP:
        raise ValueError(f'生成した旧CSVのデータ行数は{CAP}行である必要があります。')
    blanks = set() if generated else None
    rec=[]
    for position, row in enumerate(data_rows, 1):
        ti=next((i for i,x in enumerate(row) if DATE_RE.fullmatch(str(x).strip().replace('\ufeff',''))),None)
        if ti is None:
            if generated:
                if any(cell.strip() for cell in row):
                    raise ValueError(f'生成した旧CSVの位置{position}に画像時刻がありません。')
                blanks.add(position)
            continue
        ts=str(row[ti]).strip().replace('\ufeff',''); result,ri=first_overall_result(row,ti)
        tool_info=analyze_ng_tools(row)
        rec.append({'row':row[:],'timestamp_col':ti,'ts':ts,'key':image_key(ts),'result':result,'result_col':ri,
                    'tools':tool_info['tools'],'image_tools':tool_info['image_tools'],
                    'common_tools':tool_info['common_tools']})
    if not rec: raise ValueError('タイムスタンプ付きレコードが見つかりません。')
    if len(rec)>CAP: raise ValueError(f'レコード数が500を超えています： {len(rec)}')
    return {'path':path,'encoding':enc,'rows':rows,'records':rec,'width':max(map(len,data_rows),default=1),
            'blank_positions':blanks}

_PIC_SCAN_CACHE={}
def scan_pics(root, progress=None):
    root=os.path.abspath(root)
    cached=_PIC_SCAN_CACHE.get(root)
    if cached is not None:
        if progress:progress(0)
        return cached
    groups={}
    # os.scandir recursion avoids much of os.walk's Path/stat overhead on large HDD folders.
    stack=[root];scanned=0
    while stack:
        base=stack.pop()
        try:
            with os.scandir(base) as it:
                for ent in it:
                    scanned+=1
                    if progress and scanned%250==0:progress(scanned)
                    try:
                        if ent.is_dir(follow_symlinks=False):stack.append(ent.path);continue
                        name=ent.name
                        if Path(name).suffix.lower() not in PIC_EXT:continue
                        stem=Path(name).stem;km=K15_RE.search(stem);nm=PIC_RE.search(stem)
                        if km and nm:groups.setdefault(km.group(1),{})[int(nm.group(1))]=ent.path
                    except OSError:continue
        except OSError:continue
    if progress:progress(scanned)
    _PIC_SCAN_CACHE[root]=groups
    return groups

def clear_pic_scan_cache(root=None):
    if root is None:_PIC_SCAN_CACHE.clear()
    else:_PIC_SCAN_CACHE.pop(os.path.abspath(root),None)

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
            f'旧CSVと新CSVのレコード数が異なります（{len(old_records)}/{len(new_records)}）。'
            f'さらに、旧CSVで「画像あり」のレコード数（{has_photo_count}）も新CSVのレコード数と一致しないため、'
            '「画像なし=欠損」として自動対応できません。画像フォルダーとCSVの組み合わせを確認してください。'
        )
    items=[];it=iter(new_records)
    for rec in old_records:
        if photo_index.get(rec['key']):
            items.append({'old':rec,'new':next(it),'pics':photo_index.get(rec['key'],{})})
        else:
            items.append(None)  # 无照片：整条按空位处理，不占用新CSV记录
    return items

def pair_by_image_order(new, photo_index):
    """Match CSV records to image groups in timestamp order."""
    if len(photo_index) != len(new['records']):
        raise ValueError(
            f'画像セット数（{len(photo_index)}）と新CSVのレコード数（{len(new["records"])}）が一致しません。'
            '順番読込では使用する画像セットを同じ件数にしてください。'
        )
    records = []
    for key, record in zip(sorted(photo_index), new['records']):
        try:
            timestamp = datetime.strptime('20' + key[:12], '%Y%m%d%H%M%S')
        except ValueError as exc:
            raise ValueError(f'画像ファイル名の時刻が不正です：{key}') from exc
        ts = timestamp.strftime('%Y/%m/%d %H:%M:%S:') + key[12:]
        row = record['row'].copy()
        row[record['timestamp_col']] = ts
        records.append({**record, 'row': row, 'ts': ts, 'key': key})
    return {**new, 'path': '', 'records': records, 'blank_positions': None}


def align_inputs(old, new, photo_index):
    if old['blank_positions'] is not None and len(old['records']) != len(new['records']):
        raise ValueError('生成した旧CSVと新CSVのレコード数が一致しません。')
    return align_old_new_records(old['records'], new['records'], photo_index)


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
