# -*- coding: utf-8 -*-
"""Excel画像レポートのシート組み立て。

原版【模块02】の _report_* 系メソッドを、そのまま関数として取り出したもの。
openpyxl を叩くだけでUIには一切触らないので、機械的に移しただけで
中身のロジックは1行も変えていない。出来上がるExcelは原版と同じ。

UI側（tools/repeatability/tool.py）からは build_excel_report() を呼ぶ。
"""

from __future__ import annotations

import os
import re
import tempfile
import time
from collections import Counter, defaultdict

from core import lazy
from core.csv_utils import is_aggregate_judgement_tool

__all__ = [
    "build_excel_report",
    "report_has_any_image",
]


def _report_safe_sheet_title(text):
    """Excelで使用できない文字を除去し、31文字以内に収める。"""
    value = re.sub(r'[\\/*?:\[\]]', '_', str(text))
    return value[:31] or "Sheet"

def _report_valid_image_paths(detail, run_idx=None):
    """レポート原画像を優先し、実在する画像だけを返す。"""
    image_sets = detail.get("report_images") or detail.get("images", [])
    if run_idx is None:
        return [
            path for run_paths in image_sets for path in run_paths
            if path and os.path.isfile(path)
        ]
    if run_idx >= len(image_sets):
        return []
    return [path for path in image_sets[run_idx] if path and os.path.isfile(path)]

def _report_has_any_image(detail):
    return bool(_report_valid_image_paths(detail))

def _report_missing_image_runs(detail, run_count):
    return [i + 1 for i in range(run_count) if not _report_valid_image_paths(detail, i)]

def _report_tool_statistics(details):
    """分類内の全Sampleを対象にNGツールを集計する。
    同一Sample内の同一ツールは、複数回・複数ブロックに出ても1件として数える。
    戻り値: [(tool_name, sample_count, sample_nos, run_counts), ...]
    """
    sample_counts = Counter()
    sample_nos = defaultdict(list)
    run_counts = defaultdict(Counter)
    for d in details:
        tools_in_sample = set()
        for run_no, tools in enumerate(d.get("ng_tools", []), start=1):
            for tool in tools:
                name = str(tool).strip()
                if not name or is_aggregate_judgement_tool(name):
                    continue
                tools_in_sample.add(name)
                run_counts[name][run_no] += 1
        for name in tools_in_sample:
            sample_counts[name] += 1
            sample_nos[name].append(d.get("no", ""))
    result = []
    for name, count in sorted(sample_counts.items(), key=lambda x: (-x[1], x[0])):
        result.append((name, count, sample_nos[name], dict(run_counts[name])))
    return result

def _report_pattern_statistics(details):
    counts = Counter(" → ".join(d.get("machine", [])) for d in details)
    return sorted(counts.items(), key=lambda x: (-x[1], x[0]))

def _report_apply_header(cell, fill, font, alignment):
    cell.fill = fill
    cell.font = font
    cell.alignment = alignment

def _report_write_tool_sheet(ws, title, details, total_samples, run_count, styles):
    """分類全体の件数・判定パターン・NGツール総数を出力する。"""
    from openpyxl.styles import PatternFill, Font, Alignment
    title_fill, section_fill, header_fill, white_font, title_font, header_font, center, thin_border = styles
    ws.sheet_view.showGridLines = False
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=8)
    c = ws.cell(1, 1, title)
    _report_apply_header(c, title_fill, title_font, center)
    ws.row_dimensions[1].height = 28

    ws.cell(3, 1, "分類サンプル数")
    ws.cell(3, 2, len(details))
    ws.cell(4, 1, "全サンプルに対する割合")
    ws.cell(4, 2, (len(details) / total_samples) if total_samples else 0)
    ws.cell(4, 2).number_format = "0.00%"
    image_available_details = [d for d in details if _report_has_any_image(d)]
    no_image_details = [d for d in details if not _report_has_any_image(d)]
    ws.cell(5, 1, "レポート掲載サンプル数")
    ws.cell(5, 2, min(5, len(details)))
    ws.cell(6, 1, "画像なしサンプル数")
    ws.cell(6, 2, len(no_image_details))
    if no_image_details:
        no_image_fill = PatternFill("solid", fgColor="DDEBF7")
        ws.cell(6, 1).fill = no_image_fill
        ws.cell(6, 2).fill = no_image_fill
        ws.cell(6, 1).font = Font(bold=True, color="1F4E78")
        ws.cell(6, 2).font = Font(bold=True, color="1F4E78")
    ws.cell(7, 1, "画像なしSample No.")
    ws.cell(7, 2, ", ".join(str(d.get("no", "")) for d in no_image_details) or "なし")
    if no_image_details:
        ws.cell(7, 1).fill = no_image_fill
        ws.cell(7, 2).fill = no_image_fill
    ws.cell(8, 1, "NGツール集計範囲")
    ws.cell(8, 2, "本分類の全サンプル（画像の有無にかかわらず集計）")

    # 判定組合せは右側へ配置し、主要なNGツール集計を上部に表示する。
    pattern_col = 13  # M列
    ws.merge_cells(start_row=3, start_column=pattern_col, end_row=3, end_column=pattern_col + 2)
    _report_apply_header(ws.cell(3, pattern_col, "判定組合せ集計"), section_fill, white_font, center)
    for offset, text in enumerate(("判定組合せ", "件数", "分類内割合")):
        _report_apply_header(ws.cell(4, pattern_col + offset, text), header_fill, header_font, center)
    pattern_row = 5
    for pattern, count in _report_pattern_statistics(details):
        ws.cell(pattern_row, pattern_col, pattern)
        ws.cell(pattern_row, pattern_col + 1, count)
        ws.cell(pattern_row, pattern_col + 2, count / len(details) if details else 0).number_format = "0.00%"
        pattern_row += 1
    if not details:
        ws.cell(pattern_row, pattern_col, "データなし")
    ws.column_dimensions["M"].width = 42
    ws.column_dimensions["N"].width = 12
    ws.column_dimensions["O"].width = 14

    row = 10
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=8)
    _report_apply_header(ws.cell(row, 1, "NGツール集計（分類内全サンプル）"), section_fill, white_font, center)
    row += 1
    # フィルターがデータを隠さないよう、見出し行を明示的に記録する。
    headers = ["重要度", "NGツール", "NG Sample数", "分類内割合", "全サンプル比率", "該当Sample No."]
    headers += [f"第{i}回出現数" for i in range(1, run_count + 1)]
    tool_header_row = row
    for col, text in enumerate(headers, 1):
        _report_apply_header(ws.cell(tool_header_row, col, text), header_fill, header_font, center)
        ws.cell(tool_header_row, col).border = thin_border
    row += 1
    tool_stats = _report_tool_statistics(details)

    from openpyxl.styles import PatternFill, Font, Alignment
    emphasis_fills = {
        1: PatternFill("solid", fgColor="F4CCCC"),
        2: PatternFill("solid", fgColor="FCE5CD"),
        3: PatternFill("solid", fgColor="FFF2CC"),
    }
    emphasis_labels = {1: "最重要", 2: "重点", 3: "重点"}
    normal_alt_fill = PatternFill("solid", fgColor="F7FBFF")

    for rank, (name, count, nos, run_counts) in enumerate(tool_stats, start=1):
        ws.cell(row, 1, emphasis_labels.get(rank, ""))
        ws.cell(row, 2, name)
        ws.cell(row, 3, count)
        ws.cell(row, 4, count / len(details) if details else 0).number_format = "0.00%"
        ws.cell(row, 5, count / total_samples if total_samples else 0).number_format = "0.00%"
        ws.cell(row, 6, ", ".join(str(x) for x in nos))
        for run_no in range(1, run_count + 1):
            ws.cell(row, 6 + run_no, run_counts.get(run_no, 0))

        fill = emphasis_fills.get(rank)
        if fill is None and rank % 2 == 0:
            fill = normal_alt_fill
        for col in range(1, len(headers) + 1):
            cell = ws.cell(row, col)
            cell.border = thin_border
            cell.alignment = Alignment(
                horizontal="left" if col in (2, 6) else "center",
                vertical="center", wrap_text=(col in (2, 6))
            )
            if fill is not None:
                cell.fill = fill
        if rank <= 3:
            color = "9C0006" if rank == 1 else "7F6000"
            for col in range(1, len(headers) + 1):
                ws.cell(row, col).font = Font(bold=True, color=color)
            ws.row_dimensions[row].height = 30
        row += 1

    tool_data_end_row = row - 1
    if not tool_stats:
        ws.cell(row, 1, "NGツールを解析できませんでした")
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=len(headers))

    widths = {"A": 11, "B": 42, "C": 15, "D": 15, "E": 15, "F": 60}
    for i in range(1, run_count + 1):
        widths[chr(ord("F") + i)] = 15
    for col, width in widths.items():
        ws.column_dimensions[col].width = width

    ws.freeze_panes = f"A{tool_header_row + 1}"
    if tool_stats:
        last_col = ws.cell(tool_header_row, len(headers)).column_letter
        ws.auto_filter.ref = f"A{tool_header_row}:{last_col}{tool_data_end_row}"
    else:
        ws.auto_filter.ref = None

def _report_prepare_image(src_path, temp_dir, key):
    """Excel埋込用PNGを作る。壊れた画像・未対応画像はNoneを返す。"""
    if not src_path or not os.path.isfile(src_path) or not lazy.ensure_pillow():
        return None
    try:
        out = os.path.join(temp_dir, f"{key}.png")
        with lazy.Image.open(src_path) as im:
            frame = im.convert("RGB")
            frame.thumbnail((290, 105))
            frame.save(out, "PNG", optimize=True)
        return out
    except Exception:
        return None

def _report_image_slots(paths):
    """末尾 _1～_4 を固定枠へ配置し、欠番を前詰めしない。"""
    slots={1:"",2:"",3:"",4:""}
    for path in paths or []:
        if not path or not os.path.isfile(path):continue
        stem=os.path.splitext(os.path.basename(path))[0]
        match=re.search(r'(?:_|-)([1-4])$',stem)
        if match and not slots[int(match.group(1))]:slots[int(match.group(1))]=path
    return slots

def _report_write_image_sheet(ws, title, details, run_count, styles, temp_dir):
    """画像があるSampleだけを最大5件掲載し、各回のNGツールを画像直上に表示する。"""
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.styles import Alignment, PatternFill, Font
    title_fill, section_fill, header_fill, white_font, title_font, header_font, center, thin_border = styles
    ws.sheet_view.showGridLines = False
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=9)
    _report_apply_header(ws.cell(1, 1, title), title_fill, title_font, center)
    ws.row_dimensions[1].height = 28
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=9)
    ws.cell(2, 1, f"本分類のSampleを先頭から最大5件掲載します。欠けている画像は該当枠に「画像なし」と表示します。集計対象は全{len(details)}件です。")

    shown = list(details[:5])
    if not shown:
        ws.cell(4, 1, "対象Sampleはありません")
        return

    row = 4
    image_counter = 0
    for sample_index, d in enumerate(shown, start=1):
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=9)
        machine_text = " / ".join(d.get("machine", []))
        info = (f"Sample No.{d.get('no', '')}  |  判定: {machine_text}  |  "
                f"GRAY: {'有' if d.get('gray') else '無'}  |  "
                f"除外②: {'有' if d.get('ex2') else '無'}  |  "
                f"不一致: {'有' if d.get('mismatch') else '無'}")
        _report_apply_header(ws.cell(row, 1, info), section_fill, white_font, center)
        ws.row_dimensions[row].height = 24
        row += 1

        for run_idx in range(run_count):
            report_sets = d.get("report_images") or d.get("images", [])
            candidates = report_sets[run_idx] if run_idx < len(report_sets) else []
            image_slots = _report_image_slots(candidates)

            date_text = d.get("dates", [""] * run_count)[run_idx] if run_idx < len(d.get("dates", [])) else ""
            judge = d.get("machine", [""] * run_count)[run_idx] if run_idx < len(d.get("machine", [])) else ""
            run_tools = d.get("ng_tools", [])
            tool_names = run_tools[run_idx] if run_idx < len(run_tools) else []
            tool_label = "、".join(tool_names) if tool_names else "なし"
            maps = d.get("ng_tools_by_image", [])
            image_tool_map = maps[run_idx] if run_idx < len(maps) else {1:[],2:[],3:[],4:[]}
            commons = d.get("common_ng_tools", [])
            common_tool_names = commons[run_idx] if run_idx < len(commons) else []
            # 基本情報は必ず先頭行に完全表示する。
            basic_info = f"第{run_idx + 1}回  |  CSV: {date_text or '-'}  |  判定: {judge or '-'}"
            ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=9)
            basic_cell = ws.cell(row, 1, basic_info)
            basic_cell.fill = header_fill
            basic_cell.font = header_font
            basic_cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=False)
            basic_cell.border = thin_border
            ws.row_dimensions[row].height = 22
            row += 1

            # 画像1～4の直上に、同じ番号の工具ブロックでNGになった工具を表示する。
            image_label_row = row
            image_row = row + 1
            caption_row = row + 2
            ws.row_dimensions[image_label_row].height = 34
            ws.row_dimensions[image_row].height = 82
            ws.row_dimensions[caption_row].height = 18
            for slot in range(4):
                image_no = slot + 1
                start_col = 2 + slot * 2
                path = image_slots.get(image_no, "")
                specific = list(image_tool_map.get(image_no, []) or [])
                # 画像番号に確実に対応する実工具だけを表示。共通総合判定は表示しない。
                error_text="NG: " + "、".join(specific) if specific else ""
                if len(error_text)>72:error_text=error_text[:69].rstrip("、, /_")+"..."
                label_text=f"画像{image_no}"+(f"\n{error_text}" if error_text else "\nNGなし")
                ws.merge_cells(start_row=image_label_row,start_column=start_col,end_row=image_label_row,end_column=start_col+1)
                cell=ws.cell(image_label_row,start_col,label_text)
                cell.fill=PatternFill("solid",fgColor="FCE4D6" if error_text else "F3F6F9")
                cell.font=Font(size=9,bold=True,color="C00000" if error_text else "555555")
                cell.alignment=Alignment(horizontal="left",vertical="center",wrap_text=True);cell.border=thin_border
                ws.merge_cells(start_row=image_row,start_column=start_col,end_row=image_row,end_column=start_col+1)
                ws.merge_cells(start_row=caption_row,start_column=start_col,end_row=caption_row,end_column=start_col+1)
                ws.cell(image_row,start_col).alignment=center;ws.cell(caption_row,start_col).alignment=center
                if not path:
                    missing_cell=ws.cell(image_row,start_col,"画像なし")
                    missing_cell.fill=PatternFill("solid",fgColor="E7E6E6")
                    missing_cell.font=Font(size=11,bold=True,color="7F7F7F")
                    missing_cell.alignment=Alignment(horizontal="center",vertical="center")
                    ws.cell(caption_row,start_col,f"_{image_no}  画像なし")
                    ws.cell(caption_row,start_col).font=Font(size=9,color="7F7F7F")
                    ws.cell(caption_row,start_col).alignment=Alignment(horizontal="center",vertical="center")
                    continue
                caption=f"_{image_no}  {os.path.basename(path)}"
                if len(caption)>42:caption=caption[:39]+"..."
                ws.cell(caption_row,start_col,caption)
                ws.cell(caption_row,start_col).alignment=Alignment(horizontal="center",vertical="center",wrap_text=False)
                image_counter += 1
                prepared = _report_prepare_image(
                    path, temp_dir, f"{ws.title}_{sample_index}_{run_idx+1}_{slot+1}_{image_counter}"
                )
                if not prepared:
                    ws.cell(image_row, start_col, "画像読込失敗")
                    continue
                try:
                    xl_img = XLImage(prepared)
                    xl_img.width = min(xl_img.width, 290)
                    xl_img.height = min(xl_img.height, 105)
                    ws.add_image(xl_img, ws.cell(image_row, start_col).coordinate)
                except Exception:
                    ws.cell(image_row, start_col, "画像挿入失敗")
            row += 3
        ws.row_dimensions[row].height = 6
        row += 1

    ws.column_dimensions["A"].width = 3
    for col in range(2, 10):
        ws.column_dimensions[chr(64 + col)].width = 21
    ws.freeze_panes = "A4"
    ws.print_area = f"A1:I{row}"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True


# ---------------------------------------------------------------------------
# 外から呼ぶ入口
# ---------------------------------------------------------------------------
def report_has_any_image(detail) -> bool:
    """レポート用画像を1枚でも持っているか。件数表示に使う。"""
    return _report_has_any_image(detail)


def build_excel_report(out_path, details, summary, meta, run_count):
    """レポートを組み立てて保存する。

    meta には machine_model / inspection_side / target_accuracy /
    block_size / max_rows / runs（各回のCSVパス・画像フォルダ・反転有無）を入れる。
    処理の流れは原版 export_excel_image_report と同じ。
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    title_fill = PatternFill("solid", fgColor="1F4E78")
    section_fill = PatternFill("solid", fgColor="5B9BD5")
    header_fill = PatternFill("solid", fgColor="D9EAF7")
    white_font = Font(color="FFFFFF", bold=True)
    title_font = Font(color="FFFFFF", bold=True, size=15)
    header_font = Font(bold=True, color="1F1F1F")
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    thin = Side(style="thin", color="B7B7B7")
    thin_border = Border(left=thin, right=thin, top=thin, bottom=thin)
    styles = (title_fill, section_fill, header_fill, white_font, title_font,
              header_font, center, thin_border)

    gray_details = [d for d in details if d.get("gray")]
    ex2_details = [d for d in details if d.get("ex2")]
    mismatch_details = [d for d in details if d.get("mismatch")]
    total = len(details)

    model_name = meta.get("machine_model") or "機種未設定"
    side = meta.get("inspection_side", "")
    target = float(meta.get("target_accuracy", 0) or 0)

    wb = Workbook()
    wb.remove(wb.active)
    temp_obj = tempfile.TemporaryDirectory(prefix="repeatability_report_")
    temp_dir = temp_obj.name
    try:
        # 01 総合結果
        ws = wb.create_sheet("01_総合結果")
        ws.sheet_view.showGridLines = False
        ws.merge_cells("A1:H1")
        _report_apply_header(ws["A1"], title_fill, title_font, center)
        ws["A1"] = f"繰返し精度評価レポート（{model_name} / {side} / {run_count}回）"
        ws.row_dimensions[1].height = 30

        summary_rows = [
            ("レポート作成日時", time.strftime("%Y-%m-%d %H:%M:%S")),
            ("機種", model_name),
            ("検査端", side),
            ("目標一致率", target / 100.0),
            ("目標判定", "達成" if summary.get("effective_accuracy", 0) >= target else "未達"),
            ("繰返し回数", run_count),
            ("総サンプル数", total),
            ("一致サンプル数", total - summary.get("mismatch", 0)),
            ("不一致サンプル数", summary.get("mismatch", 0)),
            ("元一致率", summary.get("accuracy", 0) / 100.0),
            ("GRAYサンプル数", len(gray_details)),
            ("除外②サンプル数", len(ex2_details)),
            ("除外後有効サンプル数", summary.get("effective_total", 0)),
            ("除外後不一致数", summary.get("effective_mismatch", 0)),
            ("除外後一致率", summary.get("effective_accuracy", 0) / 100.0),
            ("反転ブロック行数", meta.get("block_size", "")),
            ("反転対象先頭行数", meta.get("max_rows", "")),
        ]
        for r, (label, value) in enumerate(summary_rows, start=3):
            ws.cell(r, 1, label)
            ws.cell(r, 2, value)
            ws.cell(r, 1).fill = header_fill
            ws.cell(r, 1).font = header_font
            if "率" in label:
                ws.cell(r, 2).number_format = "0.00%"

        runs = meta.get("runs", [])
        for run_idx in range(run_count):
            col = 4 + run_idx
            run_info = runs[run_idx] if run_idx < len(runs) else {}
            ws.cell(2, col, f"第{run_idx + 1}次")
            _report_apply_header(ws.cell(2, col), header_fill, header_font, center)
            run_judges = [d["machine"][run_idx] for d in details if run_idx < len(d["machine"])]
            ws.cell(3, col, f"OK: {run_judges.count('OK')}")
            ws.cell(4, col, f"NG: {run_judges.count('NG')}")
            ws.cell(5, col, "反転： " + ("有" if run_info.get("reverse") else "NO"))
            ws.cell(6, col, os.path.basename(run_info.get("csv", "")))
            ws.cell(7, col, "画像フォルダ： " + run_info.get("image_dir", ""))
            ws.cell(8, col, "画像フォルダ： " + (run_info.get("report_image_dir") or run_info.get("image_dir", "")))
            ws.cell(6, col).alignment = Alignment(wrap_text=True, vertical="top")
            ws.cell(7, col).alignment = Alignment(wrap_text=True, vertical="top")

        ws.column_dimensions["A"].width = 24
        ws.column_dimensions["B"].width = 20
        for col in range(4, 4 + run_count):
            ws.column_dimensions[chr(64 + col)].width = 28
        ws.freeze_panes = "A3"

        categories = [
            ("GRAY", gray_details),
            ("除外②", ex2_details),
            ("不一致", mismatch_details),
        ]
        for idx, (label, group) in enumerate(categories, start=2):
            ws_stat = wb.create_sheet(f"{idx:02d}_{label}集計")
            _report_write_tool_sheet(ws_stat, f"{label}集計", group, total, run_count, styles)
            ws_img = wb.create_sheet(f"{idx + 3:02d}_{label}画像")
            _report_write_image_sheet(ws_img, f"{label}画像（最大5件）", group, run_count, styles, temp_dir)

        # 08 全明細
        ws_all = wb.create_sheet("08_全明細")
        headers = ["No."] + [f"第{i}次判定" for i in range(1, run_count + 1)]
        headers += [f"第{i}次日時" for i in range(1, run_count + 1)]
        headers += ["画像状態", "不一致", "GRAY", "除外②", "NGツール"]
        for c, value in enumerate(headers, 1):
            _report_apply_header(ws_all.cell(1, c, value), title_fill, white_font, center)

        for r, d in enumerate(details, start=2):
            values = [d.get("no", "")] + d.get("machine", []) + d.get("dates", [])
            missing_runs = _report_missing_image_runs(d, run_count)
            image_status = "画像あり" if not missing_runs else "画像なし：" + ",".join(f"第{x}回" for x in missing_runs)
            values += [image_status, "有" if d.get("mismatch") else "", "有" if d.get("gray") else "",
                       "有" if d.get("ex2") else "", d.get("ng_tools_text", "")]
            for c, value in enumerate(values, 1):
                ws_all.cell(r, c, value)
            if missing_runs:
                fill = PatternFill("solid", fgColor="DDEBF7")
            elif d.get("ex2"):
                fill = PatternFill("solid", fgColor="FFF2CC")
            elif d.get("gray"):
                fill = PatternFill("solid", fgColor="E7E6E6")
            elif d.get("mismatch"):
                fill = PatternFill("solid", fgColor="F4CCCC")
            else:
                fill = None
            if fill:
                for c in range(1, len(headers) + 1):
                    ws_all.cell(r, c).fill = fill

        ws_all.freeze_panes = "A2"
        ws_all.auto_filter.ref = f"A1:{ws_all.cell(1, len(headers)).coordinate}"
        ws_all.column_dimensions["A"].width = 8
        for col in range(2, len(headers) + 1):
            ws_all.column_dimensions[ws_all.cell(1, col).column_letter].width = 20
        ws_all.column_dimensions[ws_all.cell(1, len(headers)).column_letter].width = 60
        ws_all.sheet_view.showGridLines = False

        wanted = ["01_総合結果", "02_GRAY集計", "05_GRAY画像", "03_除外②集計", "06_除外②画像",
                  "04_不一致集計", "07_不一致画像", "08_全明細"]
        wb._sheets = [wb[name] for name in wanted]
        wb.save(out_path)
    finally:
        try:
            temp_obj.cleanup()
        except Exception:
            pass

    return {
        "gray": len(gray_details),
        "ex2": len(ex2_details),
        "mismatch": len(mismatch_details),
        "gray_images": min(5, sum(_report_has_any_image(d) for d in gray_details)),
        "ex2_images": min(5, sum(_report_has_any_image(d) for d in ex2_details)),
        "mismatch_images": min(5, sum(_report_has_any_image(d) for d in mismatch_details)),
    }
