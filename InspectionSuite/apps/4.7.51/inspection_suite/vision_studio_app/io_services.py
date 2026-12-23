"""V35-compatible project/config/selection backups and independent per-CSV image ZIPs."""
import csv,io,json,os,re,shutil,time,zipfile,hashlib
from tempfile import NamedTemporaryFile
from pathlib import Path
try:
    from . import vision_core as core
except ImportError:
    import vision_core as core

KEYS=('d1a','d1b','d2a','d2b')

def atomic_json(path,data):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    os.replace(temp,path)
    return path

def safe_name(value):
    """English ASCII output stem; keep original labels inside the saved data."""
    original = str(value).strip()
    stem = re.sub(r'[^A-Za-z0-9._-]+', '_', original).strip('._')[:80]
    if not original.isascii():
        stem = (stem or 'item') + '_' + hashlib.sha256(original.encode('utf-8')).hexdigest()[:10]
    stem = stem or 'unnamed'
    if stem.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL', *('COM'+str(i) for i in range(1,10)), *('LPT'+str(i) for i in range(1,10))}:
        stem = 'item_' + stem
    return stem

def lane_cfg(lane,oldpath,newpath,photopath,image_mode):
    return {'name':lane.name,'old_csv':oldpath,'new_csv':newpath,'photo_folder':photopath,
            'image_mode':image_mode,'blank_positions':sorted(lane.blanks),'reversed_rows':sorted(r+1 for r in lane.rev),
            'old_record_count':len(lane.old['records']) if lane.old else 0,
            'new_record_count':len(lane.new['records']) if lane.new else 0}

def base_config(panels):
    return {'version':4,'created':time.strftime('%Y-%m-%d %H:%M:%S'),'layout':'snake_20_columns',
            'lanes':{key:{k:v for k,v in panel.state().items() if k in ('name','old_csv','photo_folder','blank_positions','reversed_rows')}
                     | {'record_count':len(panel.lane.old['records']) if panel.lane.old else 0}
                     for key,panel in panels.items()}}

def position_config(panels):
    return {'version':4,'created':time.strftime('%Y-%m-%d %H:%M:%S'),'layout':'snake_20_columns',
            'lanes':{key:{'name':p.lane.name,'blank_positions':sorted(p.lane.blanks),
                           'reversed_rows':sorted(x+1 for x in p.lane.rev),
                           'record_count':len(p.lane.items) if p.lane.items else (len(p.lane.old['records']) if p.lane.old else 0)}
                      for key,p in panels.items()}}

def write_navigation_csv(path, old, blanks):
    """Store the pre-reversal pallet order so existing row reversals still apply."""
    if len(blanks) != core.CAP - len(old['records']) or not all(1 <= p <= core.CAP for p in blanks):
        raise ValueError('必要な欠損位置をすべて指定してください。')
    target = Path(path)
    records = iter(old['records'])
    blank = [''] * old['width']
    temp = None
    try:
        with NamedTemporaryFile(mode='w', encoding='utf-8-sig', newline='',
                                dir=target.parent, delete=False) as stream:
            temp = Path(stream.name)
            writer = csv.writer(stream)
            writer.writerow(core.GENERATED_CSV_HEADER)
            for position in range(1, core.CAP + 1):
                writer.writerow(blank if position in blanks else next(records)['row'])
        os.replace(temp, target)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def zip_entries(lane,csv_kind,oldpath,newpath,photopath,image_mode="timestamp"):
    csvpath=oldpath if csv_kind=='old' else newpath
    if not csvpath or not os.path.isfile(csvpath):raise FileNotFoundError(f'{lane.name} {csv_kind} CSV: {csvpath}')
    rows=[];seen=set()
    cached = getattr(lane,'_cached_photo_path',None) == photopath
    photos = lane._photo_index if cached else core.scan_pics(photopath)
    old_matches = lane.old and lane.old['path'] == ('' if image_mode == 'sequence' else oldpath)
    if csv_kind=='old':
        old = lane.old if lane.old and lane.old['path'] == oldpath else core.read_csv(csvpath)
        for rec in old['records']:
            pics=photos.get(rec.get('key',''),{})
            paths=[p for _,p in sorted(pics.items()) if p and os.path.isfile(p)]
            rows.append((rec.get('ts',''),rec.get('ts',''),rec.get('key',''),paths))
    else:
        if lane.items and cached and old_matches and lane.new['path'] == csvpath:
            items = lane.items
        else:
            new = core.read_csv(csvpath)
            old = core.pair_by_image_order(new,photos) if image_mode == 'sequence' else core.read_csv(oldpath)
            items = core.align_inputs(old,new,photos)
        for item in items:
            if not item:continue
            rec=item.get('new') or {};old=item.get('old') or {}
            paths=[p for _,p in sorted((item.get('pics') or {}).items()) if p and os.path.isfile(p)]
            rows.append((rec.get('ts',''),old.get('ts',''),old.get('key',''),paths))
    unique=[]
    for cts,its,key,paths in rows:
        kept=[]
        for p in paths:
            ap=os.path.abspath(p)
            if ap not in seen:seen.add(ap);kept.append(p)
        unique.append((cts,its,key,kept))
    return csvpath,unique

def zip_csv_images(path,label,csv_kind,csvpath,entries,manifest=True):
    used=set();matched=0;missing=0
    rows=[['Lane','CSV_Type','CSV_Timestamp','Image_Timestamp','Image_Key','Image_File','Status']]
    target=Path(path);target.parent.mkdir(parents=True,exist_ok=True)
    with zipfile.ZipFile(target,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as zf:
        zf.write(csvpath,'CSV/'+Path(csvpath).name)
        for cts,its,key,paths in entries:
            if not paths:
                missing+=1;rows.append([label,csv_kind,cts,its,key,'','IMAGE_NOT_FOUND']);continue
            for p in paths:
                arc='Images/'+Path(p).name;base,ext=os.path.splitext(arc);n=1
                while arc in used:arc=f'{base}_{n:03d}{ext}';n+=1
                used.add(arc);zf.write(p,arc);matched+=1
                rows.append([label,csv_kind,cts,its,key,Path(p).name,'MATCH'])
        if manifest:
            buf=io.StringIO(newline='');csv.writer(buf,lineterminator='\n').writerows(rows)
            zf.writestr('manifest.csv',buf.getvalue().encode('utf-8-sig'))
        zf.writestr('README.txt',f'対象: {label} {csv_kind.upper()}\nCSV: {Path(csvpath).name}\nCSVレコード: {len(entries)}\n一致画像: {matched}\n画像未検出レコード: {missing}\n'.encode('utf-8-sig'))
    return {'path':str(path),'matched':matched,'missing':missing}

def export_corrected(folder,lanes):
    for lane in lanes.values():lane.build() # fail before generating partial outputs
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=True);stamp=time.strftime('%Y%m%d_%H%M%S');paths=[]
    for key,lane in lanes.items():
        for typ,data in (('old',lane.old),('new',lane.new)):
            blank=['']*data['width'];path=folder/f'{key}_{typ}_{stamp}.csv'
            with path.open('w',encoding=data['encoding'],newline='') as f:
                csv.writer(f,lineterminator='\n').writerows([blank[:] if item is None else item[typ]['row'] for item in lane.final])
            paths.append(str(path))
    return paths

def comparison_csv(path,name,samples):
    with open(path,'w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f);w.writerow(['Group','Position','D1_Result','D2_Result','Match','Manual','Category','Excluded_From_Statistics'])
        w.writerows([[name,s['no'],s['j1'],s['j2'],s['same'],s['manual'],
                      '搬送汚れ' if s.get('transport_dirt') else ('GRAY' if s['manual']=='GRAY' else ''),
                      'YES' if s.get('excluded') else ''] for s in samples])
    return path

def ng_stats_csv(path,name,stats):
    with open(path,'w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f)
        w.writerow(['Group','Device','Rank','NG_Tool','NG_Sample_Count','Total_Samples','Percent',
                    'Original_Image_Numbers_No_Blank_No_Reverse','Mismatch_Image_Numbers','NG_Count_Excluding_GRAY',
                    'Total_Excluding_GRAY','Percent_Excluding_GRAY','Image_Numbers_Excluding_GRAY','Mismatch_Image_Numbers_Excluding_GRAY'])
        for device,bk,gk in [('Device1','d1_base','d1_nongray'),('Device2','d2_base','d2_nongray')]:
            base=stats[bk];nongray=stats[gk];rows=[]
            for tool in set(base)|set(nongray):
                b=base.get(tool,{'count':0,'numbers':[],'mismatch_numbers':[]});g=nongray.get(tool,{'count':0,'numbers':[],'mismatch_numbers':[]})
                p=b['count']/stats['base_total']*100 if stats['base_total'] else 0
                gp=g['count']/stats['nongray_total']*100 if stats['nongray_total'] else 0
                rows.append((tool,b,g,p,gp))
            rows.sort(key=lambda x:(-x[3],-x[1]['count'],x[0]))
            for rank,(tool,b,g,p,gp) in enumerate(rows,1):
                w.writerow([name,device,rank,tool,b['count'],stats['base_total'],f'{p:.4f}',
                            ';'.join(map(str,b['numbers'])),';'.join(map(str,b.get('mismatch_numbers',[]))),
                            g['count'],stats['nongray_total'],f'{gp:.4f}',
                            ';'.join(map(str,g['numbers'])),';'.join(map(str,g.get('mismatch_numbers',[])))])
    return path
