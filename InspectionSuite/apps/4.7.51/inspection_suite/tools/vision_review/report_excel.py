# -*- coding: utf-8 -*-
"""精度UP用 Excel 評価レポート。

V4.5: 単なる NG/GRAY 画像帳票ではなく、総覧・混同行列・NGツール統計・
見逃し/過検出/GRAY の代表画像を1冊にまとめる。
"""
from __future__ import annotations
import os
from collections import Counter
from datetime import datetime

__all__ = ["export_ng_gray_image_report", "export_accuracy_report"]


def _tool_names(sample: dict) -> list[str]:
    names=[];seen=set()
    for tool in sample.get("ng_tools", []):
        name=str(tool.get("name","") if isinstance(tool,dict) else tool).strip()
        if name and name not in seen: seen.add(name);names.append(name)
    for name in sample.get("common_ng_tools", []):
        name=str(name).strip()
        if name and name not in seen: seen.add(name);names.append(name)
    return names


def _kind(sample):
    m=str(sample.get("manual_result","")).upper(); c=str(sample.get("csv_result","")).upper()
    if m=="GRAY": return "GRAY"
    if m=="NG" and c=="OK": return "見逃し"
    if m=="OK" and c=="NG": return "過検出"
    if m in ("OK","NG") and c==m: return "一致"
    return "対象外"


def _take(samples, kind, limit):
    if limit<=0:return []
    return [s for s in samples if _kind(s)==kind][:limit]


def _put_image(ws, path, cell, XLImage):
    if not path or not os.path.isfile(path):
        ws[cell]="画像なし";return False
    try:
        img=XLImage(path); mw,mh=225.0,150.0
        scale=min(mw/max(1,img.width),mh/max(1,img.height))
        img.width=max(1,int(img.width*scale));img.height=max(1,int(img.height*scale))
        ws.add_image(img,cell);return True
    except Exception:
        ws[cell]="画像読込失敗";return False


def export_accuracy_report(path: str, samples, *, miss_limit=20, false_limit=20,
                           gray_limit=10, source_csv="", note="", report=None):
    try:
        from openpyxl import Workbook
        from openpyxl.drawing.image import Image as XLImage
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.chart import BarChart, Reference
    except ImportError as exc:
        raise RuntimeError("Excelレポートには openpyxl と Pillow が必要です。\npip install openpyxl pillow") from exc

    samples=list(samples)
    valid=[s for s in samples if str(s.get('manual_result','')).upper() in ('OK','NG') and str(s.get('csv_result','')).upper() in ('OK','NG')]
    counts=Counter(_kind(s) for s in samples)
    total=len(valid); match=counts['一致']; miss=counts['見逃し']; false=counts['過検出']; gray=counts['GRAY']
    acc=(match/total) if total else 0.0
    manual_ok=sum(str(s.get('manual_result','')).upper()=='OK' for s in valid)
    manual_ng=sum(str(s.get('manual_result','')).upper()=='NG' for s in valid)
    csv_ok=sum(str(s.get('csv_result','')).upper()=='OK' for s in valid)
    csv_ng=sum(str(s.get('csv_result','')).upper()=='NG' for s in valid)
    # confusion: rows=CSV, cols=manual truth
    csvok_manualok=sum(str(s.get('csv_result','')).upper()=='OK' and str(s.get('manual_result','')).upper()=='OK' for s in valid)
    csvok_manualng=miss
    csvng_manualok=false
    csvng_manualng=sum(str(s.get('csv_result','')).upper()=='NG' and str(s.get('manual_result','')).upper()=='NG' for s in valid)

    wb=Workbook(); ws=wb.active;ws.title='総覧';ws.sheet_view.showGridLines=False
    dark='1F4E78'; light='D9EAF7'; red='F4CCCC'; yellow='FFF2CC'; grayfill='E7E6E6'; green='E2F0D9'
    thin=Side(style='thin',color='B7B7B7');border=Border(left=thin,right=thin,top=thin,bottom=thin)
    ws.merge_cells('A1:C1');ws['A1']='検査精度UP 評価レポート';ws['A1'].font=Font(size=18,bold=True,color='FFFFFF');ws['A1'].fill=PatternFill('solid',fgColor=dark);ws['A1'].alignment=Alignment(horizontal='center')
    ws['A3']='作成日時';ws['B3']=datetime.now().strftime('%Y/%m/%d %H:%M:%S')
    ws['A4']='対象CSV';ws['B4']=source_csv or '－'
    for cell in ('A3','A4'):
        ws[cell].font=Font(bold=True);ws[cell].fill=PatternFill('solid',fgColor=light)

    # 総覧は現場で一目で読める「件数 + 比率」だけにする。
    # 比率は画面の基本統計と同じく総Sample数を分母とする。
    all_total=len(samples)
    all_manual_ng=sum(str(x.get('manual_result','')).upper()=='NG' for x in samples)
    all_csv_ng=sum(str(x.get('csv_result','')).upper()=='NG' for x in samples)
    summary=[
        ('総Sample',all_total,all_total),
        ('目視結果 NG',all_manual_ng,all_total),
        ('VTV9000判定 NG',all_csv_ng,all_total),
        ('見逃し',miss,all_total),
        ('過検出',false,all_total),
        ('GRAY',gray,all_total),
    ]
    for c,h in enumerate(('評価項目','件数','比率'),1):
        x=ws.cell(6,c,h);x.font=Font(bold=True,color='FFFFFF');x.fill=PatternFill('solid',fgColor=dark);x.alignment=Alignment(horizontal='center');x.border=border
    fills={'見逃し':red,'過検出':yellow,'GRAY':grayfill}
    for rr,(name,count,denom) in enumerate(summary,start=7):
        ws.cell(rr,1,name);ws.cell(rr,2,count);ws.cell(rr,3,(count/denom if denom else 0.0));ws.cell(rr,3).number_format='0.00%'
        for cc in range(1,4):
            c=ws.cell(rr,cc);c.border=border;c.alignment=Alignment(horizontal='center' if cc>1 else 'left')
            if name in fills:c.fill=PatternFill('solid',fgColor=fills[name])
    if note:
        ws['A15']='備考 / 変更内容';ws['A15'].font=Font(bold=True);ws['A16']=note;ws.merge_cells('A16:C19');ws['A16'].alignment=Alignment(wrap_text=True,vertical='top')
    for col,w in {'A':25,'B':48,'C':16}.items():ws.column_dimensions[col].width=w

    # Tool statistics, especially false detections generated by CSV NG.
    tw=wb.create_sheet('NGツール統計');tw.sheet_view.showGridLines=False
    headers=['NGツール/理由','VTV9000判定 NG Sample','過検出','正検出（目視結果NG）','GRAY']
    for c,h in enumerate(headers,1):
        x=tw.cell(1,c,h);x.font=Font(bold=True,color='FFFFFF');x.fill=PatternFill('solid',fgColor=dark);x.alignment=Alignment(horizontal='center')
    stat={}
    for s in samples:
        names=_tool_names(s)
        if not names and str(s.get('csv_result','')).upper()=='NG': names=[str(s.get('unresolved_ng_reason','')).strip() or '具体的NG工具なし']
        for name in set(names):
            a=stat.setdefault(name,[0,0,0,0]);a[0]+=1
            k=_kind(s)
            if k=='過検出':a[1]+=1
            elif str(s.get('manual_result','')).upper()=='NG' and str(s.get('csv_result','')).upper()=='NG':a[2]+=1
            elif k=='GRAY':a[3]+=1
    for r,(name,a) in enumerate(sorted(stat.items(),key=lambda kv:(-kv[1][1],-kv[1][0],kv[0])),2):
        for c,v in enumerate([name,*a],1):tw.cell(r,c,v).border=border
    for col,w in {'A':58,'B':18,'C':14,'D':20,'E':12}.items():tw.column_dimensions[col].width=w
    tw.freeze_panes='A2';tw.auto_filter.ref=f'A1:E{max(1,tw.max_row)}'
    if stat:
        chart=BarChart();chart.title='過検出 NGツール TOP';chart.y_axis.title='件数';chart.x_axis.title='NGツール'
        maxr=min(tw.max_row,11);data=Reference(tw,min_col=3,min_row=1,max_row=maxr);cats=Reference(tw,min_col=1,min_row=2,max_row=maxr)
        chart.add_data(data,titles_from_data=True);chart.set_categories(cats);chart.height=7;chart.width=15;tw.add_chart(chart,'G2')

    selected=[('見逃し',_take(samples,'見逃し',int(miss_limit)),red),('過検出',_take(samples,'過検出',int(false_limit)),yellow),('GRAY',_take(samples,'GRAY',int(gray_limit)),grayfill)]
    missing=0;processed=0;selected_total=sum(len(x[1]) for x in selected)
    for kind,items,color in selected:
        sh=wb.create_sheet(kind);sh.sheet_view.showGridLines=False
        for col in ('A','D','G','J'):sh.column_dimensions[col].width=34
        for col in ('B','C','E','F','H','I','K','L'):sh.column_dimensions[col].width=2.5
        if not items:sh['A1']=f'{kind}は出力対象なし';continue
        row=1
        for no,s in enumerate(items,1):
            processed+=1
            if report:report(f'精度評価レポート作成中... {processed}/{selected_total}')
            sh.merge_cells(start_row=row,start_column=1,end_row=row,end_column=12);c=sh.cell(row,1,f'{kind} Case {no}　画像TS: {s.get("image_timestamp","")}');c.font=Font(bold=True,size=12);c.fill=PatternFill('solid',fgColor=color);row+=1
            tools='、'.join(_tool_names(s)) or str(s.get('unresolved_ng_reason','')).strip() or '－'
            sh.merge_cells(start_row=row,start_column=1,end_row=row,end_column=12);c=sh.cell(row,1,f'CSV TS: {s.get("timestamp","") or "－"}　VTV9000判定: {s.get("csv_result","") or "－"}　目視結果: {s.get("manual_result","") or "－"}　NGツール/理由: {tools}');c.alignment=Alignment(wrap_text=True,vertical='top');c.border=border;sh.row_dimensions[row].height=34;row+=1
            labelrow=row;imagerow=row+1;sh.row_dimensions[imagerow].height=118
            images=s.get('images',{}) or {}
            for pos,col in zip(range(1,5),(1,4,7,10)):
                c=sh.cell(labelrow,col,f'画像{pos}');c.font=Font(bold=True);c.fill=PatternFill('solid',fgColor=green);c.alignment=Alignment(horizontal='center')
                p=str((images.get(pos,{}) or {}).get('path',''))
                if not _put_image(sh,p,sh.cell(imagerow,col).coordinate,XLImage):missing+=1
                sh.cell(imagerow,col).border=border
            row+=3
        sh.freeze_panes='A1';sh.page_setup.orientation='landscape';sh.page_setup.fitToWidth=1;sh.sheet_properties.pageSetUpPr.fitToPage=True

    os.makedirs(os.path.dirname(os.path.abspath(path)),exist_ok=True);wb.save(path)
    return path,miss,false,gray,missing


def export_ng_gray_image_report(path: str, samples, *, ng_limit: int, gray_limit: int, source_csv: str = "", report=None):
    """旧API互換。V4.5では精度評価レポートへ委譲する。"""
    result=export_accuracy_report(path,samples,miss_limit=ng_limit,false_limit=ng_limit,gray_limit=gray_limit,source_csv=source_csv,report=report)
    path,miss,false,gray,missing=result
    return path, miss+false, gray, missing
