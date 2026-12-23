# Extracted numerical/report routines from the uploaded V35 source, free of Tkinter.
# UI dialogs and threading are handled by the PySide6 frontend.
import csv,os,re,json,io,time,sys,shutil,zipfile,threading,traceback
from pathlib import Path
from PIL import Image
try:
    from .vision_core import is_aggregate_judgement_tool, pallet_physical_column, align_old_new_records, read_csv, scan_pics, CAP
except ImportError:
    from vision_core import is_aggregate_judgement_tool, pallet_physical_column, align_old_new_records, read_csv, scan_pics, CAP
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.enum.shapes import MSO_SHAPE
from pptx.dml.color import RGBColor
from openpyxl import Workbook
from openpyxl.styles import Font,PatternFill,Alignment,Border,Side
from openpyxl.drawing.image import Image as XLImage
from openpyxl.utils import get_column_letter

def _report_image_bytes(path, max_w=300, max_h=135):
    from io import BytesIO
    if not path or not os.path.isfile(path) or Image is None:
        return None
    try:
        with Image.open(path) as src:
            try:
                src.draft('RGB', (max_w, max_h))
            except Exception:
                pass
            im = src.convert('RGB')
            im.thumbnail((max_w, max_h))
            bio = BytesIO()
            im.save(bio, 'JPEG', quality=72, optimize=True)
            bio.seek(0)
            return bio
    except Exception:
        return None

def _export_report_worker(review, path, progress_callback, done_callback):
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        from openpyxl.drawing.image import Image as XLImage
        from openpyxl.utils import get_column_letter
        samples = list(review.samples)
        stats = review.collect_ng_tool_statistics()
        device1 = review.app.device_name(1) or '装置1'
        device2 = review.app.device_name(2) or '装置2'
        target_rate = review.app.target_rate()
        gray_limit = review.app.gray_image_limit
        dirt_limit = review.app.dirt_image_limit
        ng_limit = review.app.ng_tool_image_limit
        dark = '1F4E78'
        white = 'FFFFFF'
        orange = 'F4B183'
        gray = 'D9E1F2'
        red = 'F4CCCC'
        green = 'E2F0D9'
        wb = Workbook()
        ws = wb.active
        ws.title = '検査結果一覧'
        ws.sheet_view.showGridLines = False
        summary = wb.create_sheet('集計サマリー', 0)
        summary.sheet_view.showGridLines = False
        all_valid = [x for x in samples if x.get('valid')]
        transport = [x for x in all_valid if x.get('transport_dirt') or x.get('excluded')]
        after_transport = [x for x in all_valid if not x.get('excluded', False)]
        gray_rows = [x for x in after_transport if x.get('manual') == 'GRAY']
        final_rows = [x for x in after_transport if x.get('manual') != 'GRAY']
        raw_match = sum((bool(x.get('same')) for x in all_valid))
        raw_mismatch = len(all_valid) - raw_match
        transport_match = sum((bool(x.get('same')) for x in after_transport))
        transport_mismatch = len(after_transport) - transport_match
        final_match = sum((bool(x.get('same')) for x in final_rows))
        final_mismatch = len(final_rows) - final_match

        def summary_ratio(n, d):
            return n / d if d else 0
        navy = '17365D'
        blue = '2F75B5'
        white = 'FFFFFF'
        text = '1F1F1F'
        muted = '666666'
        line = 'D9E2F3'
        soft = 'F3F6F9'
        soft_blue = 'EAF2F8'
        soft_orange = 'FFF2CC'
        soft_red = 'FCE4D6'
        green = '548235'
        red = 'C00000'
        orange = 'C65911'
        medium = Side(style='medium', color=navy)
        thin = Side(style='thin', color=line)
        summary.merge_cells('A1:J2')
        summary['A1'] = f'{review.name}  機差評価レポート — 集計サマリー  {device1} vs {device2}'
        summary['A1'].font = Font(size=22, bold=True, color=white)
        summary['A1'].fill = PatternFill('solid', fgColor=navy)
        summary['A1'].alignment = Alignment(horizontal='center', vertical='center')
        summary.merge_cells('A3:J3')
        summary['A3'] = f"出力日時：{time.strftime('%Y/%m/%d %H:%M:%S')}    比較対象：{device1} vs {device2}"
        summary['A3'].font = Font(size=10, color=muted)
        summary['A3'].alignment = Alignment(horizontal='right')
        final_rate = summary_ratio(final_match, len(final_rows))
        gap = final_rate - target_rate
        achieved = final_rate >= target_rate
        cards = [('両装置有効数', f'{len(all_valid):,} 件', blue), ('最終集計対象数', f'{len(final_rows):,} 件', blue), ('目標一致率', f'{target_rate:.2%}', navy), ('最終一致率', f'{final_rate:.2%}', green if achieved else red), ('目標差 / 判定', f'{gap:+.2%}  ' + ('達成' if achieved else '未達'), green if achieved else red)]
        for (title, value, color), cell_ref in zip(cards, ['A5', 'C5', 'E5', 'G5', 'I5']):
            col = summary[cell_ref].column
            summary.merge_cells(start_row=5, start_column=col, end_row=7, end_column=col + 1)
            cell = summary[cell_ref]
            cell.value = f'{title}\n{value}'
            cell.font = Font(size=13, bold=True, color=white)
            cell.fill = PatternFill('solid', fgColor=color)
            cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

        def section_title(row, title):
            summary.merge_cells(start_row=row, start_column=1, end_row=row, end_column=8)
            c = summary.cell(row, 1, title)
            c.font = Font(size=12, bold=True, color=white)
            c.fill = PatternFill('solid', fgColor=navy)
            c.alignment = Alignment(horizontal='left', vertical='center')
            summary.row_dimensions[row].height = 24

        def table_header(row, labels):
            for col, label in enumerate(labels, 1):
                c = summary.cell(row, col, label)
                c.font = Font(bold=True, color=text)
                c.fill = PatternFill('solid', fgColor='D9E2F3')
                c.alignment = Alignment(horizontal='center', vertical='center')
                c.border = Border(bottom=medium)

        def neutral_row(row, alternate=False):
            color = soft if alternate else white
            for col in range(1, 9):
                c = summary.cell(row, col)
                c.fill = PatternFill('solid', fgColor=color)
                c.border = Border(bottom=thin)
                c.alignment = Alignment(vertical='center', wrap_text=True)
        section_title(9, '1. 全体結果（除外前）')
        table_header(10, ['項目', '件数', '比率', '', '項目', '件数', '比率', '判定基準'])
        overall = [('全位置数', len(samples), '', '両装置有効数', len(all_valid), '', '両装置にOK/NG判定あり'), ('一致', raw_match, summary_ratio(raw_match, len(all_valid)), '不一致', raw_mismatch, summary_ratio(raw_mismatch, len(all_valid)), 'OK/NG または NG/OK'), ('OK / OK', sum((x.get('j1') == 'OK' and x.get('j2') == 'OK' for x in all_valid)), '', 'NG / NG', sum((x.get('j1') == 'NG' and x.get('j2') == 'NG' for x in all_valid)), '', '同一判定')]
        for row, data in enumerate(overall, 11):
            ll, ln, lp, rl, rn, rp, note = data
            vals = [ll, ln, lp, '', rl, rn, rp, note]
            for col, value in enumerate(vals, 1):
                summary.cell(row, col, value)
            for col in (3, 7):
                if isinstance(summary.cell(row, col).value, float):
                    summary.cell(row, col).number_format = '0.00%'
            neutral_row(row, row % 2 == 0)
            summary.cell(row, 4).fill = PatternFill('solid', fgColor=white)
        summary.cell(12, 5).font = Font(bold=True, color=red)
        summary.cell(12, 6).font = Font(bold=True, color=red)
        summary.cell(12, 7).font = Font(bold=True, color=red)
        section_title(15, '2. 除外項目')
        table_header(16, ['除外区分', '件数', '構成比', '除外後母数', '除外後不一致数', '除外後不一致率', '', '定義'])
        exclusions = [('搬送汚れ', len(transport), summary_ratio(len(transport), len(all_valid)), len(after_transport), transport_mismatch, summary_ratio(transport_mismatch, len(after_transport)), '', f'{device1}=OK、{device2}=NG'), ('GRAY', len(gray_rows), summary_ratio(len(gray_rows), len(after_transport)), len(final_rows), final_mismatch, summary_ratio(final_mismatch, len(final_rows)), '', '自動GRAY・人判定GRAY')]
        for row, data in enumerate(exclusions, 17):
            for col, value in enumerate(data, 1):
                summary.cell(row, col, value)
            summary.cell(row, 3).number_format = '0.00%'
            summary.cell(row, 6).number_format = '0.00%'
            neutral_row(row, row % 2 == 0)
        for row in (17, 18):
            summary.cell(row, 1).fill = PatternFill('solid', fgColor=soft_orange)
            summary.cell(row, 1).font = Font(bold=True, color=orange)
        section_title(20, '3. 最終評価（搬送汚れ・GRAY除外後）')
        table_header(21, ['評価項目', '件数', '比率', '', '評価項目', '件数', '比率', '説明'])
        final_data = [('最終集計対象', len(final_rows), '', f'最終一致 / 目標 {target_rate:.2%}', final_match, final_rate, '目標達成' if achieved else f'目標未達（差 {gap:+.2%}）'), ('最終不一致', final_mismatch, summary_ratio(final_mismatch, len(final_rows)), f'{device1} NG / {device2} OK', sum((x.get('j1') == 'NG' and x.get('j2') == 'OK' and (not x.get('excluded')) and (x.get('manual') != 'GRAY') for x in all_valid)), '', '通常の不一致')]
        for row, data in enumerate(final_data, 22):
            ll, ln, lp, rl, rn, rp, note = data
            vals = [ll, ln, lp, '', rl, rn, rp, note]
            for col, value in enumerate(vals, 1):
                summary.cell(row, col, value)
            for col in (3, 7):
                if isinstance(summary.cell(row, col).value, float):
                    summary.cell(row, col).number_format = '0.00%'
            neutral_row(row, row % 2 == 0)
            summary.cell(row, 4).fill = PatternFill('solid', fgColor=white)
        for col in (5, 6, 7):
            summary.cell(22, col).font = Font(size=12, bold=True, color=green)
        for col in (1, 2, 3):
            summary.cell(23, col).font = Font(size=12, bold=True, color=red)
        section_title(25, '4. 判定組合せ内訳')
        table_header(26, ['判定組合せ', '件数', '構成比', '', '判定組合せ', '件数', '構成比', '分類'])
        combos = [(f'{device1} OK / {device2} OK', sum((x.get('j1') == 'OK' and x.get('j2') == 'OK' for x in all_valid)), summary_ratio(sum((x.get('j1') == 'OK' and x.get('j2') == 'OK' for x in all_valid)), len(all_valid)), f'{device1} NG / {device2} NG', sum((x.get('j1') == 'NG' and x.get('j2') == 'NG' for x in all_valid)), summary_ratio(sum((x.get('j1') == 'NG' and x.get('j2') == 'NG' for x in all_valid)), len(all_valid)), '一致'), (f'{device1} OK / {device2} NG', sum((x.get('j1') == 'OK' and x.get('j2') == 'NG' for x in all_valid)), summary_ratio(sum((x.get('j1') == 'OK' and x.get('j2') == 'NG' for x in all_valid)), len(all_valid)), f'{device1} NG / {device2} OK', sum((x.get('j1') == 'NG' and x.get('j2') == 'OK' for x in all_valid)), summary_ratio(sum((x.get('j1') == 'NG' and x.get('j2') == 'OK' for x in all_valid)), len(all_valid)), '搬送汚れ / 通常不一致')]
        for row, data in enumerate(combos, 27):
            ll, ln, lp, rl, rn, rp, note = data
            vals = [ll, ln, lp, '', rl, rn, rp, note]
            for col, value in enumerate(vals, 1):
                summary.cell(row, col, value)
            summary.cell(row, 3).number_format = '0.00%'
            summary.cell(row, 7).number_format = '0.00%'
            neutral_row(row, row % 2 == 0)
            summary.cell(row, 4).fill = PatternFill('solid', fgColor=white)
        summary.merge_cells('A31:J32')
        summary['A31'] = '最終一致率・最終不一致率は、搬送汚れおよびGRAYを除外した後のサンプルを母数として算出しています。'
        summary['A31'].font = Font(size=10, italic=True, color=muted)
        summary['A31'].alignment = Alignment(wrap_text=True, vertical='center')
        for col, width in {'A': 27, 'B': 13, 'C': 14, 'D': 3, 'E': 29, 'F': 13, 'G': 14, 'H': 39, 'I': 18, 'J': 18}.items():
            summary.column_dimensions[col].width = width
        for row in range(1, 33):
            summary.row_dimensions[row].height = max(summary.row_dimensions[row].height or 15, 20)
        summary.row_dimensions[1].height = 30
        summary.row_dimensions[5].height = 32
        summary.freeze_panes = 'A9'
        summary.sheet_properties.pageSetUpPr.fitToPage = True
        summary.page_setup.fitToWidth = 1
        summary.page_setup.fitToHeight = 1
        summary.page_setup.orientation = 'landscape'
        summary.print_area = 'A1:J32'
        ws.merge_cells('A1:N1')
        ws['A1'] = f'{review.name} 機差評価レポート — 詳細結果  {device1} vs {device2}'
        ws['A1'].font = Font(size=16, bold=True, color=white)
        ws['A1'].fill = PatternFill('solid', fgColor=dark)
        ws['A1'].alignment = Alignment(horizontal='center')
        headers = ['位置', '行', '列', f'{device1}画像時刻', f'{device1}判定', f'{device2}画像時刻', f'{device2}判定', '人判定', '一致', '分類', '統計除外', f'{device1} NGツール', f'{device2} NGツール', '備考']
        for c, h in enumerate(headers, 1):
            cell = ws.cell(3, c, h)
            cell.font = Font(bold=True, color=white)
            cell.fill = PatternFill('solid', fgColor=dark)
            cell.alignment = Alignment(horizontal='center')
        for idx, sample in enumerate(samples, 4):
            x, y = (sample.get('x'), sample.get('y'))
            cat = '搬送汚れ' if sample.get('transport_dirt') else 'GRAY' if sample.get('manual') == 'GRAY' else 'NG不一致' if sample.get('valid') and (not sample.get('same')) else ''
            vals = [sample.get('no'), (sample.get('no', 1) - 1) // 20 + 1, pallet_physical_column(sample.get('no', 1)), x['old']['ts'] if x else '', sample.get('j1', ''), y['old']['ts'] if y else '', sample.get('j2', ''), sample.get('manual', ''), '○' if sample.get('same') else '', cat, '対象外' if sample.get('excluded') else '', ', '.join(x['new']['tools']) if x else '', ', '.join(y['new']['tools']) if y else '', sample.get('auto_gray_reason', '')]
            for c, v in enumerate(vals, 1):
                ws.cell(idx, c, v)
            if cat:
                color = orange if cat == '搬送汚れ' else gray if cat == 'GRAY' else red
                for c in range(1, 15):
                    ws.cell(idx, c).fill = PatternFill('solid', fgColor=color)
        for i, w in enumerate([9, 7, 7, 23, 11, 23, 11, 12, 8, 14, 10, 38, 38, 20], 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = 'A4'
        ws.auto_filter.ref = f'A3:N{len(samples) + 3}'
        progress_callback(8, '検査結果一覧を作成しました')
        gray_samples = [x for x in samples if x.get('manual') == 'GRAY'][:gray_limit]
        dirt_samples = [x for x in samples if x.get('transport_dirt') or x.get('manual') == '搬送汚れ'][:dirt_limit]
        candidate_samples = {}
        for sample in samples:
            if not sample.get('valid') or sample.get('excluded'):
                continue
            names = []
            for side in ('x', 'y'):
                item = sample.get(side)
                names.extend(item.get('new', {}).get('tools', []) if item else [])
            for tool in dict.fromkeys((str(x).strip() for x in names if str(x).strip())):
                if not is_aggregate_judgement_tool(tool):
                    candidate_samples.setdefault(tool, []).append(sample)
        used_sample_keys = set()
        tools = []

        def report_sample_key(sample):
            x, y = (sample.get('x'), sample.get('y'))
            return (x.get('old', {}).get('ts', '') if x else '', y.get('old', {}).get('ts', '') if y else '', sample.get('no'))

        def priority(sample, tool):
            x, y = (sample.get('x'), sample.get('y'))
            d1 = set(x.get('new', {}).get('tools', []) or []) if x else set()
            d2 = set(y.get('new', {}).get('tools', []) or []) if y else set()
            if tool in d1 and tool in d2:
                return 0
            if tool in d1 or tool in d2:
                return 1
            return 2
        ordered_tools = sorted(candidate_samples.items(), key=lambda kv: (-len(kv[1]), kv[0]))
        for tool, candidates in ordered_tools:
            candidates = sorted(candidates, key=lambda sm: (priority(sm, tool), sm.get('no', 999999)))
            unique = [sm for sm in candidates if report_sample_key(sm) not in used_sample_keys]
            repeated = [sm for sm in candidates if report_sample_key(sm) in used_sample_keys]
            selected = (unique + repeated)[:ng_limit]
            for sm in selected:
                used_sample_keys.add(report_sample_key(sm))
            if selected:
                tools.append((tool, selected))
        total_ng_groups = sum((len(group) for _, group in tools))
        total_images = (len(gray_samples) + len(dirt_samples) + total_ng_groups) * 8
        completed = 0

        def add_eight_sheet(sheet, title, sample, row, focus_tool=None):
            nonlocal completed
            x, y = (sample.get('x'), sample.get('y'))
            sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=8)
            sheet.cell(row, 1, title)
            sheet.cell(row, 1).font = Font(bold=True, color=white)
            sheet.cell(row, 1).fill = PatternFill('solid', fgColor=dark)
            for device, device_label, item, pics in ((1, device1, x, x.get('pics') or {} if x else {}), (2, device2, y, y.get('pics') or {} if y else {})):
                label_row = row + 1 + (device - 1) * 6
                image_row = label_row + 1
                new_record = item.get('new', {}) if item else {}
                per_image = new_record.get('image_tools', {}) or {}
                common_tools = new_record.get('common_tools', []) or []
                for no in range(1, 5):
                    col = 1 + (no - 1) * 2
                    image_errors = list(per_image.get(no, []) or [])
                    if focus_tool:
                        error_text = 'NG: ' + focus_tool if focus_tool in image_errors else ''
                    else:
                        error_parts = []
                        if image_errors:
                            error_parts.append('NG: ' + ', '.join(image_errors))
                        if common_tools:
                            error_parts.append('共通NG: ' + ', '.join(common_tools))
                        error_text = ' / '.join(error_parts)
                    if len(error_text) > 72:
                        error_text = error_text[:69].rstrip('、, /_') + '...'
                    label = f'{device_label} 画像{no}' + (f'\n{error_text}' if error_text else '\nNGなし')
                    sheet.merge_cells(start_row=label_row, start_column=col, end_row=label_row, end_column=col + 1)
                    label_cell = sheet.cell(label_row, col, label)
                    label_cell.font = Font(bold=True, color='C00000' if error_text else '1F1F1F', size=9)
                    label_cell.fill = PatternFill('solid', fgColor='FCE4D6' if error_text else 'F3F6F9')
                    label_cell.alignment = Alignment(horizontal='left', vertical='center', wrap_text=True)
                    sheet.row_dimensions[label_row].height = 34
                    sheet.merge_cells(start_row=image_row, start_column=col, end_row=image_row + 3, end_column=col + 1)
                    bio = _report_image_bytes(pics.get(no))
                    if bio:
                        pic = XLImage(bio)
                        pic.anchor = f'{get_column_letter(col)}{image_row}'
                        sheet.add_image(pic)
                    else:
                        sheet.cell(image_row, col, '画像なし').alignment = Alignment(horizontal='center', vertical='center')
                    for rr in range(image_row, image_row + 4):
                        sheet.row_dimensions[rr].height = 38
                    completed += 1
                    pct = 8 + int(82 * completed / max(1, total_images))
                    progress_callback(pct, f'画像を処理中：{completed}/{total_images}')
            return row + 14
        for sheet_name, group in (('GRAY', gray_samples), ('搬送汚れ', dirt_samples)):
            sh = wb.create_sheet(sheet_name)
            sh.sheet_view.showGridLines = False
            row = 1
            for sample in group:
                row = add_eight_sheet(sh, f"{sheet_name}  位置 {sample.get('no')}  {device1}={sample.get('j1', '')} / {device2}={sample.get('j2', '')}", sample, row)
            for c in range(1, 9):
                sh.column_dimensions[get_column_letter(c)].width = 20
        toc = wb.create_sheet('NGツール目次')
        toc.sheet_view.showGridLines = False
        toc.merge_cells('A1:G2')
        toc['A1'] = f'{review.name}  NGツール画像対照 目次  {device1} vs {device2}'
        toc['A1'].font = Font(size=18, bold=True, color=white)
        toc['A1'].fill = PatternFill('solid', fgColor=dark)
        toc['A1'].alignment = Alignment(horizontal='center', vertical='center')
        toc.merge_cells('A3:G3')
        toc['A3'] = f'各NGツール最大 {ng_limit} 組。両装置NGを優先し、次に片側NGを選びます。画像セットの重複は可能な限り避けます。フィルター後、「画像対照へ移動」をクリックしてください。'
        toc['A3'].font = Font(size=10, color='666666')
        toc_headers = ['No.', 'NGツール', '代表位置', f'{device1}判定', f'{device2}判定', '該当装置', '画像対照へ移動']
        for col, label in enumerate(toc_headers, 1):
            cell = toc.cell(5, col, label)
            cell.font = Font(bold=True, color=white)
            cell.fill = PatternFill('solid', fgColor='2F75B5')
            cell.alignment = Alignment(horizontal='center', vertical='center')
        detail = wb.create_sheet('NGツール画像対照')
        detail.sheet_view.showGridLines = False
        row = 1
        detail.merge_cells('A1:H2')
        detail['A1'] = f'{review.name}  機差評価 — 画像対照  {device1} vs {device2}'
        detail['A1'].font = Font(size=18, bold=True, color=white)
        detail['A1'].fill = PatternFill('solid', fgColor=dark)
        detail['A1'].alignment = Alignment(horizontal='center', vertical='center')
        detail['A3'] = '目次へ戻る'
        detail['A3'].hyperlink = "#'NGツール目次'!A1"
        detail['A3'].style = 'Hyperlink'
        row = 5
        for tool_index, (tool, group_samples) in enumerate(tools, 1):
            target_row = row
            representative = group_samples[0]
            x, y = (representative.get('x'), representative.get('y'))
            d1_tools = set(x.get('new', {}).get('tools', []) or []) if x else set()
            d2_tools = set(y.get('new', {}).get('tools', []) or []) if y else set()
            devices = f'{device1}・{device2}' if tool in d1_tools and tool in d2_tools else device1 if tool in d1_tools else device2
            toc_row = 5 + tool_index
            positions = ', '.join((str(sample.get('no')) for sample in group_samples))
            toc.cell(toc_row, 1, tool_index)
            toc.cell(toc_row, 2, tool)
            toc.cell(toc_row, 3, positions)
            toc.cell(toc_row, 4, representative.get('j1', ''))
            toc.cell(toc_row, 5, representative.get('j2', ''))
            toc.cell(toc_row, 6, f'{devices} / {len(group_samples)}組')
            link = toc.cell(toc_row, 7, '画像対照を表示')
            link.hyperlink = f"#'NGツール画像対照'!A{target_row}"
            link.style = 'Hyperlink'
            link.alignment = Alignment(horizontal='center')
            fill = 'E2F0D9' if tool_index % 2 else 'D9EAF7'
            for col in range(1, 8):
                toc.cell(toc_row, col).fill = PatternFill('solid', fgColor=fill)
                toc.cell(toc_row, col).alignment = Alignment(vertical='center', wrap_text=True)
            for group_index, sample in enumerate(group_samples, 1):
                row = add_eight_sheet(detail, f"NGツール：{tool}  グループ {group_index}/{len(group_samples)}  位置 {sample.get('no')}", sample, row, focus_tool=tool)
            back_cell = detail.cell(row - 1, 8, '目次へ戻る')
            back_cell.hyperlink = "#'NGツール目次'!A1"
            back_cell.style = 'Hyperlink'
            back_cell.alignment = Alignment(horizontal='right')
        toc.auto_filter.ref = f'A5:G{max(5, 5 + len(tools))}'
        toc.freeze_panes = 'A6'
        for col, width in {'A': 7, 'B': 58, 'C': 12, 'D': 13, 'E': 13, 'F': 16, 'G': 20}.items():
            toc.column_dimensions[col].width = width
        toc.sheet_properties.pageSetUpPr.fitToPage = True
        toc.page_setup.fitToWidth = 1
        toc.page_setup.fitToHeight = 0
        toc.page_setup.orientation = 'landscape'
        for c in range(1, 9):
            detail.column_dimensions[get_column_letter(c)].width = 20
        detail.freeze_panes = 'A5'
        device1_fill = 'DDEBF7'
        device2_fill = 'E2F0D9'
        sh = wb.create_sheet('NGツール統計')
        sh.append(['装置', '順位', 'NGツール', 'NG数', '対象数', '比率', '元画像番号'])
        for cell in sh[1]:
            cell.font = Font(bold=True, color=white)
            cell.fill = PatternFill('solid', fgColor=dark)
            cell.alignment = Alignment(horizontal='center', vertical='center')
        ng_row = 2
        for device, key, fill_color in ((device1, 'd1_base', device1_fill), (device2, 'd2_base', device2_fill)):
            ranked = sorted(stats.get(key, {}).items(), key=lambda kv: (-kv[1].get('count', 0), kv[0]))
            for rank, (tool, data) in enumerate(ranked, 1):
                count = data.get('count', 0)
                ratio = count / stats['base_total'] if stats['base_total'] else 0
                sh.append([device, rank, tool, count, stats['base_total'], ratio, ';'.join(map(str, data.get('numbers', [])))])
                for col in range(1, 8):
                    sh.cell(ng_row, col).fill = PatternFill('solid', fgColor=fill_color)
                    sh.cell(ng_row, col).alignment = Alignment(vertical='center', wrap_text=col in (3, 7))
                sh.cell(ng_row, 6).number_format = '0.0%'
                ng_row += 1
        for col, w in {'A': 14, 'B': 8, 'C': 55, 'D': 12, 'E': 12, 'F': 12, 'G': 70}.items():
            sh.column_dimensions[col].width = w
        sh.freeze_panes = 'A2'
        sh.auto_filter.ref = f'A1:G{max(1, sh.max_row)}'
        sh.sheet_properties.pageSetUpPr.fitToPage = True
        sh.page_setup.fitToWidth = 1
        sh.page_setup.fitToHeight = 0
        sh.page_setup.orientation = 'landscape'

        def category_tool_rows(category_samples, side):
            counter = {}
            number_map = {}
            for sample in category_samples:
                item = sample.get(side)
                if not item:
                    continue
                names = set((str(name).strip() for name in item.get('new', {}).get('tools', []) or [] if str(name).strip()))
                names = {name for name in names if not is_aggregate_judgement_tool(name)}
                for name in names:
                    counter[name] = counter.get(name, 0) + 1
                    number_map.setdefault(name, []).append(sample.get('no'))
            return sorted(((name, count, number_map.get(name, [])) for name, count in counter.items()), key=lambda x: (-x[1], x[0]))

        def add_category_tool_sheet(sheet_name, title, category_samples):
            cat = wb.create_sheet(sheet_name)
            cat.sheet_view.showGridLines = False
            cat.merge_cells('A1:G2')
            cat['A1'] = f'{review.name}  {title}  エラーツール分析'
            cat['A1'].font = Font(size=17, bold=True, color=white)
            cat['A1'].fill = PatternFill('solid', fgColor=dark)
            cat['A1'].alignment = Alignment(horizontal='center', vertical='center')
            cat.merge_cells('A3:G3')
            cat['A3'] = f'{title}サンプル数：{len(category_samples)}件。比率 = 当該ツール検出サンプル数 ÷ {title}サンプル数。同一サンプル内で同じツールが複数回出ても1件として集計します。'
            cat['A3'].font = Font(color='666666')
            cat['A3'].alignment = Alignment(wrap_text=True)
            headers = ['装置', '順位', 'エラーツール', '該当数', f'{title}対象数', '分類内占比', '該当位置']
            for col, label in enumerate(headers, 1):
                cell = cat.cell(5, col, label)
                cell.font = Font(bold=True, color=white)
                cell.fill = PatternFill('solid', fgColor=dark)
                cell.alignment = Alignment(horizontal='center', vertical='center')
            row = 6
            for device, side, fill_color in ((device1, 'x', device1_fill), (device2, 'y', device2_fill)):
                rows = category_tool_rows(category_samples, side)
                if not rows:
                    cat.cell(row, 1, device)
                    cat.cell(row, 3, '該当ツールなし')
                    for col in range(1, 8):
                        cat.cell(row, col).fill = PatternFill('solid', fgColor=fill_color)
                    row += 1
                    continue
                for rank, (tool, count, positions) in enumerate(rows, 1):
                    ratio = count / len(category_samples) if category_samples else 0
                    values = [device, rank, tool, count, len(category_samples), ratio, ';'.join(map(str, positions))]
                    for col, value in enumerate(values, 1):
                        cell = cat.cell(row, col, value)
                        cell.fill = PatternFill('solid', fgColor=fill_color)
                        cell.alignment = Alignment(vertical='center', wrap_text=col in (3, 7))
                    cat.cell(row, 6).number_format = '0.0%'
                    row += 1
            for col, w in {'A': 14, 'B': 8, 'C': 58, 'D': 12, 'E': 14, 'F': 14, 'G': 65}.items():
                cat.column_dimensions[col].width = w
            cat.freeze_panes = 'A6'
            cat.auto_filter.ref = f'A5:G{max(5, row - 1)}'
            cat.sheet_properties.pageSetUpPr.fitToPage = True
            cat.page_setup.fitToWidth = 1
            cat.page_setup.fitToHeight = 0
            cat.page_setup.orientation = 'landscape'
        gray_analysis_samples = [x for x in samples if x.get('valid') and x.get('manual') == 'GRAY']
        dirt_analysis_samples = [x for x in samples if x.get('valid') and (x.get('transport_dirt') or x.get('manual') == '搬送汚れ')]
        add_category_tool_sheet('GRAYツール分析', 'GRAY', gray_analysis_samples)
        add_category_tool_sheet('搬送汚れツール分析', '搬送汚れ', dirt_analysis_samples)
        progress_callback(92, 'Excelファイルを保存しています')
        wb.save(path)
        progress_callback(100, '完了')
        done_callback(True, path)
    except Exception as exc:
        done_callback(False, f'{type(exc).__name__}: {exc}')

def write_combined_ppt(self, path, progress_callback=lambda n, t: None):
    from pathlib import Path
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]
    navy = RGBColor(23, 54, 93)
    blue = RGBColor(47, 117, 181)
    white = RGBColor(255, 255, 255)
    light_blue = RGBColor(221, 235, 247)
    light_green = RGBColor(226, 240, 217)
    orange = RGBColor(198, 89, 17)
    gray = RGBColor(127, 140, 141)
    red = RGBColor(192, 0, 0)
    green = RGBColor(84, 130, 53)
    device1 = self.device_name(1)
    device2 = self.device_name(2)
    target = self.target_rate()

    def progress(v, t):
        progress_callback(v, t)

    def add_rect(slide, x, y, w, h, fill, line=None, radius=False):
        shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
        shape.fill.solid()
        shape.fill.fore_color.rgb = fill
        shape.line.color.rgb = line or fill
        return shape

    def add_text(slide, text, x, y, w, h, size=18, bold=False, color=RGBColor(31, 31, 31), align=PP_ALIGN.LEFT, fill=None):
        if fill is not None:
            add_rect(slide, x, y, w, h, fill)
        box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tf = box.text_frame
        tf.clear()
        tf.word_wrap = True
        tf.vertical_anchor = MSO_ANCHOR.MIDDLE
        p = tf.paragraphs[0]
        p.text = str(text)
        p.alignment = align
        p.font.name = 'Yu Gothic'
        p.font.size = Pt(size)
        p.font.bold = bold
        p.font.color.rgb = color
        return box

    def title(slide, text, sub=''):
        add_rect(slide, 0, 0, 13.333, 0.72, navy)
        add_text(slide, text, 0.35, 0.07, 12.6, 0.48, 24, True, white, PP_ALIGN.LEFT)
        if sub:
            add_text(slide, sub, 0.38, 0.77, 12.3, 0.35, 10, False, RGBColor(90, 90, 90))

    def add_image_contain(slide, path, x, y, w, h):
        if not path or not os.path.isfile(path):
            add_text(slide, '画像なし', x, y, w, h, 12, False, RGBColor(100, 100, 100), PP_ALIGN.CENTER, RGBColor(245, 245, 245))
            return
        try:
            from PIL import Image as PILImage
            with PILImage.open(path) as im:
                iw, ih = im.size
            scale = min(w / iw, h / ih)
            pw = iw * scale
            ph = ih * scale
            slide.shapes.add_picture(path, Inches(x + (w - pw) / 2), Inches(y + (h - ph) / 2), Inches(pw), Inches(ph))
        except Exception:
            add_text(slide, '画像読込失敗', x, y, w, h, 11, False, red, PP_ALIGN.CENTER, RGBColor(252, 228, 214))

    def stats(review):
        st = review.stats
        raw_valid = sum((1 for sm in review.samples if sm.get('valid')))
        valid = st.get('gray_valid', 0)
        same = st.get('gray_same', 0)
        return (raw_valid, valid, same, valid - same, same / valid if valid else 0, st.get('gray_count', 0), st.get('excluded', 0))
    slide = prs.slides.add_slide(blank)
    add_rect(slide, 0, 0, 13.333, 7.5, navy)
    add_text(slide, 'PLA・PLB 統合検査レポート', 0.65, 1.55, 12, 0.9, 30, True, white, PP_ALIGN.CENTER)
    add_text(slide, f'{device1} vs {device2}', 0.65, 2.58, 12, 0.55, 22, True, RGBColor(190, 220, 245), PP_ALIGN.CENTER)
    add_text(slide, f"出力日時：{time.strftime('%Y/%m/%d %H:%M:%S')}", 0.65, 5.65, 12, 0.35, 12, False, white, PP_ALIGN.CENTER)
    progress(8, '表紙を作成しました')
    slide = prs.slides.add_slide(blank)
    title(slide, '集計サマリー', f'{device1} vs {device2}  |  目標一致率 {target:.2%}')
    rows = []
    for name, review in (('PLA', self.ra), ('PLB', self.rb)):
        raw, v, s, d, r, g, e = stats(review)
        rows.append((name, raw, v, s, d, r, g, e))
    cards = [('A側（PLA）一致率', f'{rows[0][5]:.2%}', light_green), ('B側（PLB）一致率', f'{rows[1][5]:.2%}', light_blue), ('A側目標判定', '達成' if rows[0][5] >= target else '未達', RGBColor(226, 239, 218) if rows[0][5] >= target else RGBColor(244, 204, 204)), ('B側目標判定', '達成' if rows[1][5] >= target else '未達', RGBColor(226, 239, 218) if rows[1][5] >= target else RGBColor(244, 204, 204))]
    for i, (lab, val, color) in enumerate(cards):
        x = 0.45 + i * 3.18
        add_rect(slide, x, 1.25, 2.85, 1.22, color, navy, True)
        add_text(slide, lab, x + 0.15, 1.36, 2.55, 0.3, 13, True, navy, PP_ALIGN.CENTER)
        add_text(slide, val, x + 0.15, 1.72, 2.55, 0.55, 24, True, green if '率' in lab and float(val.strip('%')) >= target * 100 or val == '達成' else red if val == '未達' else navy, PP_ALIGN.CENTER)
    heads = ['区分', '排除前総数', '最終対象', '一致', '不一致', '一致率', 'GRAY', '搬送汚れ']
    widths = [1.45, 1.35, 1.25, 1.1, 1.1, 1.25, 1.15, 1.35]
    x0 = 0.72
    y0 = 3.05
    x = x0
    for h, w in zip(heads, widths):
        add_text(slide, h, x, y0, w, 0.48, 12, True, white, PP_ALIGN.CENTER, blue)
        x += w
    rows[0] = ('A側（PLA）',) + rows[0][1:]
    rows[1] = ('B側（PLB）',) + rows[1][1:]
    for ri, row in enumerate(rows):
        x = x0
        y = y0 + 0.48 + ri * 0.58
        fill = light_green if ri == 0 else light_blue
        vals = [row[0], row[1], row[2], row[3], row[4], f'{row[5]:.2%}', row[6], row[7]]
        for v, w in zip(vals, widths):
            add_text(slide, v, x, y, w, 0.54, 12, True, RGBColor(31, 31, 31), PP_ALIGN.CENTER, fill)
            x += w
    progress(18, '集計サマリーを作成しました')

    def side_tools(items):
        counts = {}
        for sm in items:
            names = set()
            for side in ('x', 'y'):
                item = sm.get(side)
                if item:
                    names.update((str(v).strip() for v in item.get('new', {}).get('tools', []) or [] if str(v).strip()))
            for name in names:
                if not is_aggregate_judgement_tool(name):
                    counts[name] = counts.get(name, 0) + 1
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    for side_label, review, side_fill in (('A側（PLA）', self.ra, light_green), ('B側（PLB）', self.rb, light_blue)):
        gray_items = [sm for sm in review.samples if sm.get('valid') and sm.get('manual') == 'GRAY']
        dirt_items = [sm for sm in review.samples if sm.get('valid') and (sm.get('transport_dirt') or sm.get('manual') == '搬送汚れ')]
        slide = prs.slides.add_slide(blank)
        title(slide, f'{side_label} GRAY・搬送汚れ エラーツール占比分析', 'A側とB側を混合せず個別集計')
        for ci, (label, items, color) in enumerate((('GRAY', gray_items, gray), ('搬送汚れ', dirt_items, orange))):
            x = 0.42 + ci * 6.48
            add_text(slide, f'{label}  対象数：{len(items)}件', x, 1.1, 6.08, 0.48, 15, True, white, PP_ALIGN.LEFT, color)
            ranked = side_tools(items)[:8]
            for ri, (tool, count) in enumerate(ranked):
                y = 1.72 + ri * 0.61
                pct = count / len(items) if items else 0
                add_text(slide, str(ri + 1), x, y, 0.38, 0.52, 10, True, navy, PP_ALIGN.CENTER, side_fill)
                add_text(slide, tool, x + 0.42, y, 4.22, 0.52, 9, ri < 3, RGBColor(31, 31, 31), PP_ALIGN.LEFT, RGBColor(255, 255, 255))
                add_text(slide, f'{count}件\n{pct:.1%}', x + 4.68, y, 1.4, 0.52, 10, True, color, PP_ALIGN.CENTER, RGBColor(248, 248, 248))
            if not ranked:
                add_text(slide, '該当ツールなし', x, 2.0, 6.08, 0.7, 14, False, RGBColor(100, 100, 100), PP_ALIGN.CENTER, RGBColor(245, 245, 245))
    progress(28, 'A側・B側の工具占比分析を作成しました')
    candidate = {}
    for group, review in (('A側', self.ra), ('B側', self.rb)):
        for sm in review.samples:
            if not sm.get('valid') or sm.get('excluded'):
                continue
            names = set()
            for side in ('x', 'y'):
                item = sm.get(side)
                if item:
                    names.update(item.get('new', {}).get('tools', []) or [])
            for tool in names:
                if tool and (not is_aggregate_judgement_tool(tool)):
                    candidate.setdefault(tool, []).append((group, sm))
    selected_tools = sorted(candidate.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    total_groups = sum((min(self.ng_tool_image_limit, len(v)) for _, v in selected_tools))
    done = 0
    for tool, entries in selected_tools:
        for group, sm in entries[:self.ng_tool_image_limit]:
            slide = prs.slides.add_slide(blank)
            title(slide, 'NGツール画像対照', f"対象：{tool}  |  {group} 位置 {sm.get('no')}  |  {device1}={sm.get('j1', '')} / {device2}={sm.get('j2', '')}")
            for di, (label, item, fill) in enumerate(((device1, sm.get('x'), light_blue), (device2, sm.get('y'), light_green))):
                y = 1.22 + di * 3.0
                add_text(slide, label, 0.35, y, 1.15, 0.36, 12, True, navy, PP_ALIGN.CENTER, fill)
                pics = item.get('pics') or {} if item else {}
                rec = item.get('new', {}) if item else {}
                per = rec.get('image_tools', {}) or {}
                common = rec.get('common_tools', []) or []
                for no in range(1, 5):
                    x = 1.58 + (no - 1) * 2.9
                    specific = list(per.get(no, []) or [])
                    parts = []
                    if specific:
                        parts.append('NG: ' + ', '.join(specific))
                    if common:
                        parts.append('共通NG: ' + ', '.join(common))
                    tool_text = ' / '.join(parts) if parts else 'NGなし'
                    hit = tool in specific or tool in common
                    add_text(slide, f'画像{no}  {tool_text}', x, y, 2.72, 0.42, 8, True, red if hit else RGBColor(80, 80, 80), PP_ALIGN.LEFT, RGBColor(244, 204, 204) if hit else fill)
                    add_image_contain(slide, pics.get(no), x, y + 0.45, 2.72, 2.25)
            done += 1
            progress(28 + int(52 * done / max(1, total_groups)), f'NGツール画像を作成中：{done}/{total_groups}')

    def category_slides(group, category, items, limit, color):
        for sm in items[:limit]:
            slide = prs.slides.add_slide(blank)
            title(slide, f'{group} {category} 画像対照', f"位置 {sm.get('no')}  |  {device1}={sm.get('j1', '')} / {device2}={sm.get('j2', '')}")
            for di, (label, item, fill) in enumerate(((device1, sm.get('x'), light_blue), (device2, sm.get('y'), light_green))):
                y = 1.22 + di * 3.0
                add_text(slide, label, 0.35, y, 1.15, 0.36, 12, True, navy, PP_ALIGN.CENTER, fill)
                pics = item.get('pics') or {} if item else {}
                rec = item.get('new', {}) if item else {}
                per = rec.get('image_tools', {}) or {}
                common = rec.get('common_tools', []) or []
                for no in range(1, 5):
                    x = 1.58 + (no - 1) * 2.9
                    specific = list(per.get(no, []) or [])
                    parts = []
                    if specific:
                        parts.append('NG: ' + ', '.join(specific))
                    if common:
                        parts.append('共通NG: ' + ', '.join(common))
                    add_text(slide, f'画像{no}  ' + (' / '.join(parts) if parts else 'NGなし'), x, y, 2.72, 0.42, 8, True, red if parts else RGBColor(80, 80, 80), PP_ALIGN.LEFT, RGBColor(252, 228, 214) if parts else fill)
                    add_image_contain(slide, pics.get(no), x, y + 0.45, 2.72, 2.25)
    category_slides('A側', 'GRAY', [sm for sm in self.ra.samples if sm.get('manual') == 'GRAY'], self.gray_image_limit, gray)
    category_slides('B側', 'GRAY', [sm for sm in self.rb.samples if sm.get('manual') == 'GRAY'], self.gray_image_limit, gray)
    category_slides('A側', '搬送汚れ', [sm for sm in self.ra.samples if sm.get('transport_dirt') or sm.get('manual') == '搬送汚れ'], self.dirt_image_limit, orange)
    category_slides('B側', '搬送汚れ', [sm for sm in self.rb.samples if sm.get('transport_dirt') or sm.get('manual') == '搬送汚れ'], self.dirt_image_limit, orange)
    progress(94, 'PPTを保存しています')
    prs.save(path)
    progress(100, '完了')
    return path

def write_full_combined_xlsx(self, path, progress_callback=lambda n, t: None):
    from pathlib import Path
    wb = Workbook()
    overview = wb.active
    overview.title = '集計サマリー'
    navy = '17365D'
    blue = '2F75B5'
    white = 'FFFFFF'
    green = '548235'
    red = 'C00000'
    soft_blue = 'DDEBF7'
    soft_green = 'E2F0D9'
    soft_gray = 'F3F6F9'
    soft_orange = 'FFF2CC'
    line = 'D9E2F3'
    thin = Side(style='thin', color=line)
    device1 = self.device_name(1)
    device2 = self.device_name(2)
    target = self.target_rate()

    def progress(v, t):
        progress_callback(v, t)
    overview.sheet_view.showGridLines = False
    overview.merge_cells('A1:J2')
    overview['A1'] = f'機差評価レポート  PLA・PLB  {device1} vs {device2}'
    overview['A1'].font = Font(size=21, bold=True, color=white)
    overview['A1'].fill = PatternFill('solid', fgColor=navy)
    overview['A1'].alignment = Alignment(horizontal='center', vertical='center')
    overview.merge_cells('A3:J3')
    overview['A3'] = f"出力日時：{time.strftime('%Y/%m/%d %H:%M:%S')}"
    overview['A3'].alignment = Alignment(horizontal='right')
    headers = ['区分', '排除前総数', '最終対象数', '一致数', '不一致数', '一致率', 'GRAY数', '搬送汚れ数', '目標一致率', '判定']
    for c, h in enumerate(headers, 1):
        cell = overview.cell(5, c, h)
        cell.font = Font(bold=True, color=white)
        cell.fill = PatternFill('solid', fgColor=blue)
        cell.alignment = Alignment(horizontal='center')
    for r, (name, review, fill) in enumerate((('A側（PLA）', self.ra, soft_green), ('B側（PLB）', self.rb, soft_blue)), 6):
        st = review.stats
        raw_valid = sum((1 for sm in review.samples if sm.get('valid')))
        valid = st.get('gray_valid', 0)
        same = st.get('gray_same', 0)
        gray = st.get('gray_count', 0)
        dirt = st.get('excluded', 0)
        rate = same / valid if valid else 0
        vals = [name, raw_valid, valid, same, valid - same, rate, gray, dirt, target, '達成' if rate >= target else '未達']
        for c, v in enumerate(vals, 1):
            overview.cell(r, c, v).fill = PatternFill('solid', fgColor=fill)
            overview.cell(r, c).border = Border(bottom=thin)
            overview.cell(r, c).alignment = Alignment(horizontal='center')
        overview.cell(r, 6).number_format = '0.00%'
        overview.cell(r, 9).number_format = '0.00%'
    for col, w in {'A': 18, 'B': 14, 'C': 14, 'D': 12, 'E': 12, 'F': 13, 'G': 12, 'H': 15, 'I': 14, 'J': 12}.items():
        overview.column_dimensions[col].width = w
    overview.freeze_panes = 'A5'
    progress(12, '総合集計を作成しました')

    def add_detail(group, review):
        ws = wb.create_sheet(f'{group}検査結果')
        ws.sheet_view.showGridLines = False
        ws.merge_cells('A1:N2')
        ws['A1'] = f'機差評価 — 詳細結果 {group}  {device1} vs {device2}'
        ws['A1'].font = Font(size=17, bold=True, color=white)
        ws['A1'].fill = PatternFill('solid', fgColor=navy)
        ws['A1'].alignment = Alignment(horizontal='center')
        hs = ['位置', '行', '列', f'{device1}画像時刻', f'{device1}判定', f'{device2}画像時刻', f'{device2}判定', '人判定', '一致', '分類', '統計除外', f'{device1} NGツール', f'{device2} NGツール', '備考']
        for c, h in enumerate(hs, 1):
            ws.cell(4, c, h).font = Font(bold=True, color=white)
            ws.cell(4, c).fill = PatternFill('solid', fgColor=blue)
        for r, sm in enumerate(review.samples, 5):
            x, y = (sm.get('x'), sm.get('y'))
            cat = '搬送汚れ' if sm.get('transport_dirt') else 'GRAY' if sm.get('manual') == 'GRAY' else '不一致' if sm.get('valid') and (not sm.get('same')) else ''
            vals = [sm.get('no'), (sm.get('no', 1) - 1) // 20 + 1, pallet_physical_column(sm.get('no', 1)), x['old']['ts'] if x else '', sm.get('j1', ''), y['old']['ts'] if y else '', sm.get('j2', ''), sm.get('manual', ''), '○' if sm.get('same') else '', cat, '対象外' if sm.get('excluded') else '', ', '.join(x['new']['tools']) if x else '', ', '.join(y['new']['tools']) if y else '', sm.get('auto_gray_reason', '')]
            row_fill = soft_gray if r % 2 else 'FFFFFF'
            for c, v in enumerate(vals, 1):
                ws.cell(r, c, v)
                ws.cell(r, c).fill = PatternFill('solid', fgColor=row_fill)
                ws.cell(r, c).alignment = Alignment(vertical='center', wrap_text=c in (12, 13, 14))
            if cat == 'GRAY':
                for c in range(1, 15):
                    ws.cell(r, c).fill = PatternFill('solid', fgColor='E7E6E6')
            elif cat == '搬送汚れ':
                for c in range(1, 15):
                    ws.cell(r, c).fill = PatternFill('solid', fgColor=soft_orange)
        for c, w in enumerate([9, 7, 7, 23, 11, 23, 11, 12, 8, 14, 10, 38, 38, 20], 1):
            ws.column_dimensions[get_column_letter(c)].width = w
        ws.freeze_panes = 'A5'
        ws.auto_filter.ref = f'A4:N{len(review.samples) + 4}'
    add_detail('PLA', self.ra)
    add_detail('PLB', self.rb)
    progress(28, '集計サマリーを作成しました')
    cs = wb.create_sheet('A側・B側工具分析')
    cs.sheet_view.showGridLines = False
    cs.merge_cells('A1:F2')
    cs['A1'] = 'A側・B側 GRAY・搬送汚れ エラーツール占比分析'
    cs['A1'].font = Font(size=17, bold=True, color=white)
    cs['A1'].fill = PatternFill('solid', fgColor=navy)
    cs['A1'].alignment = Alignment(horizontal='center')

    def side_merged_tools(items):
        counts = {}
        positions = {}
        for sm in items:
            names = set()
            for side in ('x', 'y'):
                item = sm.get(side)
                if item:
                    names.update((str(x).strip() for x in item.get('new', {}).get('tools', []) or [] if str(x).strip()))
            for name in names:
                if is_aggregate_judgement_tool(name):
                    continue
                counts[name] = counts.get(name, 0) + 1
                positions.setdefault(name, []).append(sm.get('no'))
        return sorted(((n, c, positions[n]) for n, c in counts.items()), key=lambda x: (-x[1], x[0]))

    def write_side_category(start, side_label, title, items, fill):
        cs.merge_cells(start_row=start, start_column=1, end_row=start, end_column=6)
        cs.cell(start, 1, f'{side_label}  {title}  対象数：{len(items)}件')
        cs.cell(start, 1).font = Font(bold=True, color=white)
        cs.cell(start, 1).fill = PatternFill('solid', fgColor=fill)
        hs = ['順位', 'エラーツール', '該当数', '分類対象数', '分類内占比', '該当位置']
        for c, h in enumerate(hs, 1):
            cs.cell(start + 1, c, h)
            cs.cell(start + 1, c).font = Font(bold=True)
            cs.cell(start + 1, c).fill = PatternFill('solid', fgColor='D9E2F3')
        row = start + 2
        for rank, (tool, count, pos) in enumerate(side_merged_tools(items), 1):
            vals = [rank, tool, count, len(items), count / len(items) if items else 0, ';'.join(map(str, pos))]
            for c, v in enumerate(vals, 1):
                cs.cell(row, c, v)
                cs.cell(row, c).alignment = Alignment(vertical='center', wrap_text=c in (2, 6))
            cs.cell(row, 5).number_format = '0.0%'
            row += 1
        if row == start + 2:
            cs.cell(row, 2, '該当ツールなし')
            row += 1
        return row + 2
    report_row = 4
    for side_label, review, side_color in (('A側（PLA）', self.ra, '548235'), ('B側（PLB）', self.rb, '2F75B5')):
        gray_items = [sm for sm in review.samples if sm.get('valid') and sm.get('manual') == 'GRAY']
        dirt_items = [sm for sm in review.samples if sm.get('valid') and (sm.get('transport_dirt') or sm.get('manual') == '搬送汚れ')]
        report_row = write_side_category(report_row, side_label, 'GRAY', gray_items, side_color)
        report_row = write_side_category(report_row, side_label, '搬送汚れ', dirt_items, side_color)
    for col, w in {'A': 8, 'B': 60, 'C': 12, 'D': 14, 'E': 14, 'F': 75}.items():
        cs.column_dimensions[col].width = w
    cs.freeze_panes = 'A4'
    progress(42, 'A側・B側の分類別工具分析を作成しました')

    def add_photo_sheet(group, category, items, limit, color):
        sh = wb.create_sheet(f'{group}_{category}画像')
        sh.sheet_view.showGridLines = False
        sh.merge_cells('A1:H2')
        sh['A1'] = f'{group} {category} 画像対照（画像別NGツール表示）'
        sh['A1'].font = Font(size=16, bold=True, color=white)
        sh['A1'].fill = PatternFill('solid', fgColor=color)
        sh['A1'].alignment = Alignment(horizontal='center')
        row = 4
        shown = 0
        for sm in items:
            if shown >= limit:
                break
            x, y = (sm.get('x'), sm.get('y'))
            pics1 = x.get('pics') or {} if x else {}
            pics2 = y.get('pics') or {} if y else {}
            if not pics1 and (not pics2):
                continue
            sh.merge_cells(start_row=row, start_column=1, end_row=row, end_column=8)
            sh.cell(row, 1, f"位置 {sm.get('no')}  {device1}={sm.get('j1', '')} / {device2}={sm.get('j2', '')}")
            sh.cell(row, 1).font = Font(bold=True, color=white)
            sh.cell(row, 1).fill = PatternFill('solid', fgColor=color)
            for di, (label, item, pics, device_fill) in enumerate(((device1, x, pics1, soft_blue), (device2, y, pics2, soft_green))):
                lr = row + 1 + di * 6
                ir = lr + 1
                rec = item.get('new', {}) if item else {}
                per_image = rec.get('image_tools', {}) or {}
                common = rec.get('common_tools', []) or []
                for no in range(1, 5):
                    col = 1 + (no - 1) * 2
                    specific = list(per_image.get(no, []) or [])
                    parts = []
                    if specific:
                        parts.append('NG: ' + ', '.join(specific))
                    if common:
                        parts.append('共通NG: ' + ', '.join(common))
                    error_text = ' / '.join(parts) if parts else 'NGなし'
                    if len(error_text) > 90:
                        error_text = error_text[:87].rstrip('、, /_') + '...'
                    sh.merge_cells(start_row=lr, start_column=col, end_row=lr, end_column=col + 1)
                    h = sh.cell(lr, col, f'{label} 画像{no}\n{error_text}')
                    h.font = Font(bold=True, color='C00000' if parts else '1F1F1F', size=9)
                    h.fill = PatternFill('solid', fgColor='FCE4D6' if parts else device_fill)
                    h.alignment = Alignment(horizontal='left', vertical='center', wrap_text=True)
                    sh.row_dimensions[lr].height = 34
                    sh.merge_cells(start_row=ir, start_column=col, end_row=ir + 3, end_column=col + 1)
                    bio = _report_image_bytes(pics.get(no))
                    if bio:
                        img = XLImage(bio)
                        img.anchor = f'{get_column_letter(col)}{ir}'
                        sh.add_image(img)
                    else:
                        sh.cell(ir, col, '画像なし').alignment = Alignment(horizontal='center', vertical='center')
                    for rr in range(ir, ir + 4):
                        sh.row_dimensions[rr].height = 38
            row += 14
            shown += 1
        for c in range(1, 9):
            sh.column_dimensions[get_column_letter(c)].width = 20
    add_photo_sheet('A側', 'GRAY', [sm for sm in self.ra.samples if sm.get('manual') == 'GRAY'], self.gray_image_limit, '7F8C8D')
    add_photo_sheet('B側', 'GRAY', [sm for sm in self.rb.samples if sm.get('manual') == 'GRAY'], self.gray_image_limit, '7F8C8D')
    add_photo_sheet('A側', '搬送汚れ', [sm for sm in self.ra.samples if sm.get('transport_dirt') or sm.get('manual') == '搬送汚れ'], self.dirt_image_limit, 'C65911')
    add_photo_sheet('B側', '搬送汚れ', [sm for sm in self.rb.samples if sm.get('transport_dirt') or sm.get('manual') == '搬送汚れ'], self.dirt_image_limit, 'C65911')
    candidate_tools = {}
    for group, review in (('A側', self.ra), ('B側', self.rb)):
        for sm in review.samples:
            if not sm.get('valid') or sm.get('excluded'):
                continue
            names = []
            for side in ('x', 'y'):
                item = sm.get(side)
                if item:
                    names.extend(item.get('new', {}).get('tools', []) or [])
            for tool in dict.fromkeys((str(v).strip() for v in names if str(v).strip())):
                if not is_aggregate_judgement_tool(tool):
                    candidate_tools.setdefault(tool, []).append((group, sm))
    ng_sheet = wb.create_sheet('NGツール画像対照')
    ng_sheet.sheet_view.showGridLines = False
    ng_sheet.merge_cells('A1:H2')
    ng_sheet['A1'] = f'PLA・PLB統合 機差評価 — 画像対照  {device1} vs {device2}'
    ng_sheet['A1'].font = Font(size=18, bold=True, color=white)
    ng_sheet['A1'].fill = PatternFill('solid', fgColor=navy)
    ng_sheet['A1'].alignment = Alignment(horizontal='center')
    ng_sheet.merge_cells('A3:H3')
    ng_sheet['A3'] = f'各NGツール最大 {self.ng_tool_image_limit} 組。画像見出しに、その画像固有のNGツールと共通NGツールを表示します。'
    ng_sheet['A3'].font = Font(color='666666')
    ng_sheet['A3'].alignment = Alignment(wrap_text=True)
    ng_row = 5
    for tool, entries in sorted(candidate_tools.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        selected = entries[:self.ng_tool_image_limit]
        for index, (group, sm) in enumerate(selected, 1):
            x, y = (sm.get('x'), sm.get('y'))
            pics1 = x.get('pics') or {} if x else {}
            pics2 = y.get('pics') or {} if y else {}
            if not pics1 and (not pics2):
                continue
            ng_sheet.merge_cells(start_row=ng_row, start_column=1, end_row=ng_row, end_column=8)
            title = ng_sheet.cell(ng_row, 1, f"NGツール：{tool}  |  {group} 位置 {sm.get('no')}  |  組 {index}/{len(selected)}  |  {device1}={sm.get('j1', '')} / {device2}={sm.get('j2', '')}")
            title.font = Font(bold=True, color=white)
            title.fill = PatternFill('solid', fgColor=navy)
            for di, (label, item, pics, device_fill) in enumerate(((device1, x, pics1, soft_blue), (device2, y, pics2, soft_green))):
                lr = ng_row + 1 + di * 6
                ir = lr + 1
                rec = item.get('new', {}) if item else {}
                per_image = rec.get('image_tools', {}) or {}
                common = rec.get('common_tools', []) or []
                for no in range(1, 5):
                    col = 1 + (no - 1) * 2
                    specific = list(per_image.get(no, []) or [])
                    parts = []
                    if specific:
                        parts.append('NG: ' + ', '.join(specific))
                    if common:
                        parts.append('共通NG: ' + ', '.join(common))
                    error_text = ' / '.join(parts) if parts else 'NGなし'
                    focus_hit = tool in specific or tool in common
                    if len(error_text) > 90:
                        error_text = error_text[:87].rstrip('、, /_') + '...'
                    ng_sheet.merge_cells(start_row=lr, start_column=col, end_row=lr, end_column=col + 1)
                    hc = ng_sheet.cell(lr, col, f'{label} 画像{no}\n{error_text}')
                    hc.font = Font(bold=True, color='C00000' if focus_hit else '9C0006' if parts else '1F1F1F', size=9)
                    hc.fill = PatternFill('solid', fgColor='F4CCCC' if focus_hit else 'FCE4D6' if parts else device_fill)
                    hc.alignment = Alignment(horizontal='left', vertical='center', wrap_text=True)
                    ng_sheet.row_dimensions[lr].height = 36
                    ng_sheet.merge_cells(start_row=ir, start_column=col, end_row=ir + 3, end_column=col + 1)
                    bio = _report_image_bytes(pics.get(no))
                    if bio:
                        img = XLImage(bio)
                        img.anchor = f'{get_column_letter(col)}{ir}'
                        ng_sheet.add_image(img)
                    else:
                        ng_sheet.cell(ir, col, '画像なし').alignment = Alignment(horizontal='center', vertical='center')
                    for rr in range(ir, ir + 4):
                        ng_sheet.row_dimensions[rr].height = 38
            ng_row += 14
    for c in range(1, 9):
        ng_sheet.column_dimensions[get_column_letter(c)].width = 20
    ng_sheet.freeze_panes = 'A5'
    progress(86, '分類画像とNGツール画像対照を作成しました')
    wb.save(path)
    progress(100, '完了')
    return path

def write_combined_results(self, path):
    target_rate = self.target_rate()
    wb = Workbook()
    overview = wb.active
    overview.title = '総合集計'
    navy = '1F4E78'
    blue = '2F75B5'
    white = 'FFFFFF'
    green = '548235'
    red = 'C00000'
    orange = 'C65911'
    soft_green = 'E2F0D9'
    soft_blue = 'D9E2F3'
    soft_red = 'FCE4D6'
    soft_orange = 'FFF2CC'
    soft_gray = 'F3F6F9'
    line = 'D9E2F3'
    thin = Side(style='thin', color=line)
    overview.sheet_view.showGridLines = False
    overview.merge_cells('A1:H2')
    overview['A1'] = f'機差評価レポート — 総合結果  {self.device_name(1)} vs {self.device_name(2)}'
    overview['A1'].font = Font(size=22, bold=True, color=white)
    overview['A1'].fill = PatternFill('solid', fgColor=navy)
    overview['A1'].alignment = Alignment(horizontal='center', vertical='center')
    overview.merge_cells('A3:H3')
    overview['A3'] = f"出力日時：{time.strftime('%Y/%m/%d %H:%M:%S')}    比較対象：{self.device_name(1)} vs {self.device_name(2)}"
    overview['A3'].font = Font(color='666666')
    overview['A3'].alignment = Alignment(horizontal='right')
    headers = ['区分', '最終対象数', '一致数', '不一致数', '一致率', '目標一致率', '目標差', '達成判定']
    for col, label in enumerate(headers, 1):
        c = overview.cell(5, col, label)
        c.font = Font(bold=True, color=white)
        c.fill = PatternFill('solid', fgColor=blue)
        c.alignment = Alignment(horizontal='center')
    combined = {'valid': 0, 'same': 0, 'gray': 0, 'excluded': 0}
    for row, (name, review, fill) in enumerate((('PLA', self.ra, soft_green), ('PLB', self.rb, soft_blue)), 6):
        st = review.stats
        valid = st.get('gray_valid', 0)
        same = st.get('gray_same', 0)
        diff = valid - same
        gray = st.get('gray_count', 0)
        excluded = st.get('excluded', 0)
        rate = same / valid if valid else 0
        vals = [name, valid, same, diff, rate, target_rate, rate - target_rate, '達成' if rate >= target_rate else '未達']
        for col, value in enumerate(vals, 1):
            c = overview.cell(row, col, value)
            c.fill = PatternFill('solid', fgColor=fill)
            c.border = Border(bottom=thin)
            c.alignment = Alignment(horizontal='center')
        overview.cell(row, 5).number_format = '0.00%'
        overview.cell(row, 6).number_format = '0.00%'
        overview.cell(row, 7).number_format = '+0.00%;-0.00%;0.00%'
        combined['valid'] += valid
        combined['same'] += same
        combined['gray'] += gray
        combined['excluded'] += excluded
    row = 8
    valid = combined['valid']
    same = combined['same']
    diff = valid - same
    rate = same / valid if valid else 0
    vals = ['PLA + PLB', valid, same, diff, rate, target_rate, rate - target_rate, '達成' if rate >= target_rate else '未達']
    for col, value in enumerate(vals, 1):
        c = overview.cell(row, col, value)
        c.font = Font(size=12, bold=True, color=green if col in (1, 2, 3, 5) else red if col in (4, 6) else '1F1F1F')
        c.fill = PatternFill('solid', fgColor='FFFFFF')
        c.border = Border(top=Side(style='medium', color=navy), bottom=thin)
        c.alignment = Alignment(horizontal='center')
    overview.cell(row, 5).number_format = '0.00%'
    overview.cell(row, 6).number_format = '0.00%'
    overview.cell(row, 7).number_format = '+0.00%;-0.00%;0.00%'
    overview.merge_cells('A11:H12')
    overview['A11'] = 'PLA比較結果とPLB比較結果は同一ファイル内の別シートに収録されています。淡緑色のタブはPLA、淡青色のタブはPLBです。'
    overview['A11'].alignment = Alignment(wrap_text=True, vertical='center')
    overview['A11'].font = Font(color='666666')
    for col, width in {'A': 18, 'B': 16, 'C': 13, 'D': 13, 'E': 14, 'F': 14, 'G': 16, 'H': 19}.items():
        overview.column_dimensions[col].width = width
    overview.freeze_panes = 'A5'
    overview.sheet_properties.tabColor = '1F4E78'

    def add_result_sheet(title, review, tab_color, row_fill):
        ws = wb.create_sheet(title)
        ws.sheet_properties.tabColor = tab_color
        ws.sheet_view.showGridLines = False
        ws.merge_cells('A1:N2')
        ws['A1'] = f'{title}  {self.device_name(1)} vs {self.device_name(2)} 比較結果'
        ws['A1'].font = Font(size=18, bold=True, color=white)
        ws['A1'].fill = PatternFill('solid', fgColor=navy)
        ws['A1'].alignment = Alignment(horizontal='center', vertical='center')
        headers = ['位置', '行', '列', f'{self.device_name(1)}画像時刻', f'{self.device_name(1)}判定', f'{self.device_name(2)}画像時刻', f'{self.device_name(2)}判定', '人判定', '一致', '分類', '統計除外', f'{self.device_name(1)} NGツール', f'{self.device_name(2)} NGツール', '備考']
        for col, label in enumerate(headers, 1):
            c = ws.cell(4, col, label)
            c.font = Font(bold=True, color=white)
            c.fill = PatternFill('solid', fgColor=blue)
            c.alignment = Alignment(horizontal='center', vertical='center')
        for row, sample in enumerate(review.samples, 5):
            x, y = (sample.get('x'), sample.get('y'))
            category = '搬送汚れ' if sample.get('transport_dirt') else 'GRAY' if sample.get('manual') == 'GRAY' else '不一致' if sample.get('valid') and (not sample.get('same')) else ''
            vals = [sample.get('no'), (sample.get('no', 1) - 1) // 20 + 1, pallet_physical_column(sample.get('no', 1)), x['old']['ts'] if x else '', sample.get('j1', ''), y['old']['ts'] if y else '', sample.get('j2', ''), sample.get('manual', ''), '○' if sample.get('same') else '', category, '対象外' if sample.get('excluded') else '', ', '.join(x['new']['tools']) if x else '', ', '.join(y['new']['tools']) if y else '', sample.get('auto_gray_reason', '')]
            for col, value in enumerate(vals, 1):
                c = ws.cell(row, col, value)
                c.fill = PatternFill('solid', fgColor=row_fill if row % 2 else 'FFFFFF')
                c.border = Border(bottom=thin)
                c.alignment = Alignment(vertical='center', wrap_text=col in (12, 13, 14))
            if category == '不一致':
                ws.cell(row, 10).font = Font(bold=True, color=red)
            elif category == '搬送汚れ':
                ws.cell(row, 10).font = Font(bold=True, color='C65911')
        widths = [9, 7, 7, 23, 11, 23, 11, 12, 8, 14, 10, 38, 38, 20]
        for col, width in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(col)].width = width
        ws.freeze_panes = 'A5'
        ws.auto_filter.ref = f'A4:N{len(review.samples) + 4}'
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.page_setup.orientation = 'landscape'
    add_result_sheet('PLA比較結果', self.ra, 'E2F0D9', soft_green)
    add_result_sheet('PLB比較結果', self.rb, 'D9E2F3', soft_blue)
    wb.save(path)
    return path
