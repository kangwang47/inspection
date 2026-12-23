# -*- coding: utf-8 -*-
"""人工分類・精度UPの計算部分（画面に一切依存しない）。

原版【模块06】の vr_* 関数群と、Sample構築・統計・画像移動・入出力の
ロジックをそのまま移植したもの。判定条件も数式も変えていない。

画面から切り離してあるので、ここだけ単体で動かして数字を検算できる。
"""

from __future__ import annotations

import csv
import os
import re
import shutil

from core.csv_utils import extract_ng_tool_details, is_aggregate_judgement_tool
from core.image_resolver import ImagePathResolver

__all__ = [
    "VR_IMAGE_EXTENSIONS",
    "vr_clean", "vr_is_date_text", "vr_date_to_image_key",
    "vr_find_csv_timestamp", "vr_get_csv_result", "vr_extract_ng_tools",
    "vr_read_csv_file", "vr_parse_csv",
    "vr_extract_image_timestamp", "vr_extract_image_number", "vr_scan_images", "vr_resolve_images_from_records",
    "build_samples", "apply_selected_csv", "resolve_anchor_index",
    "row_status", "ng_tool_names", "row_tag",
    "accuracy_for_csv", "calculate_statistics", "calculate_tool_statistics",
    "move_sample_images", "export_manual_csv",
    "read_manual_result_file", "apply_imported_records",
    "timestamp_check_lines",
]

# 人工分類/精度UPはJPGのみを対象にする。BMP・TXT等は無視する（原版と同じ）。
VR_IMAGE_EXTENSIONS = {".jpg", ".jpeg"}


# ---------------------------------------------------------------------------
# CSV 側の解析
# ---------------------------------------------------------------------------
def vr_clean(value) -> str:
    if value is None:
        return ""
    return str(value).strip().replace("﻿", "")


def vr_is_date_text(value) -> bool:
    value = vr_clean(value)
    return bool(re.match(r"^\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}:\d{3}$", value))


def vr_date_to_image_key(date_text) -> str:
    """2026/08/27 17:12:02:404 -> 260827171202404"""
    value = vr_clean(date_text)
    m = re.match(r"(\d{4})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2}):(\d{2}):(\d{3})", value)
    if not m:
        return ""
    yyyy, mm, dd, hh, mi, ss, ms = m.groups()
    return f"{yyyy[2:]}{mm}{dd}{hh}{mi}{ss}{ms}"


def vr_find_csv_timestamp(row):
    for i, value in enumerate(row):
        if vr_is_date_text(value):
            return i, vr_clean(value)
    return None, ""


def vr_get_csv_result(row):
    """CSV構造: タイムスタンプ ... ... 判定（判定位置＝タイムスタンプ＋3）"""
    date_index, date_text = vr_find_csv_timestamp(row)
    if date_index is None:
        return "", date_text
    judge_index = date_index + 3
    if judge_index >= len(row):
        return "", date_text
    result = vr_clean(row[judge_index]).upper()
    if result in ("OK", "NG"):
        return result, date_text
    return "", date_text


def vr_extract_ng_tools(row):
    """R から次の R までを1つのツールブロックとし、ブロック内にNGがあればそのツール名を採用する。

    同一Sample内では同じツールを1回だけカウントする。
    """
    result = []
    seen = set()
    n = len(row)
    i = 0
    while i < n:
        if vr_clean(row[i]).upper() != "R":
            i += 1
            continue
        start = i
        j = i + 1
        while j < n and vr_clean(row[j]).upper() != "R":
            j += 1
        block = row[start:j]
        tool_name = vr_clean(block[4]) if len(block) >= 5 else ""
        block_upper = [vr_clean(x).upper() for x in block]
        if (tool_name and not is_aggregate_judgement_tool(tool_name)
                and "NG" in block_upper and tool_name not in seen):
            seen.add(tool_name)
            result.append({"name": tool_name, "number": vr_clean(block[1]) if len(block) > 1 else ""})
        i = j
    return result


def vr_read_csv_file(path: str):
    encodings = ["cp932", "shift_jis", "utf-8-sig", "utf-8"]
    last_error = None
    for encoding in encodings:
        try:
            with open(path, "r", encoding=encoding, errors="strict", newline="") as f:
                rows = list(csv.reader(f))
            return rows, encoding
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"CSV読み込み失敗：\n{last_error}")


def vr_parse_csv(path: str):
    rows, encoding = vr_read_csv_file(path)
    records = []
    for original_row_index, row in enumerate(rows):
        if not row:
            continue
        csv_result, timestamp = vr_get_csv_result(row)
        if not timestamp:
            continue
        details = extract_ng_tool_details(row)
        tool_names = list(details.get("names", []))

        # 共通解析器で拾えない場合はVisionReview側のRブロック解析で再確認
        fallback_tools = vr_extract_ng_tools(row)

        if not tool_names and fallback_tools:
            tool_names = [
                tool.get("name", "")
                for tool in fallback_tools
                if tool.get("name")
            ]
        # A端CSVは主判定NGでも工具ごとのOK/NGを記録しない行がある。
        # その場合は架空の工具を作らず、共通理由として明示する。
        common_tools = list(details.get("common_tools", []))
        image_tools = details.get("image_tools", {1: [], 2: [], 3: [], 4: []})

        # 画像番号を断定できないNG工具は、4画像共通の理由として表示する。
        has_image_specific_tools = any(image_tools.get(i, []) for i in range(1, 5))
        if tool_names and not has_image_specific_tools and not common_tools:
            common_tools.extend(tool_names)

        unresolved_reason = ""
        if csv_result == "NG" and not tool_names:
            unresolved_reason = "CSV主判定はNGですが、具体的なNG工具はCSVに記録されていません"
            common_tools.append(unresolved_reason)
        records.append({
            "csv_row_index": original_row_index,
            "timestamp": timestamp,
            "image_key": vr_date_to_image_key(timestamp),
            "csv_result": csv_result,
            "ng_tools": (
                fallback_tools
                if fallback_tools and {
                    tool.get("name")
                    for tool in fallback_tools
                    if tool.get("name")
                } == set(tool_names)
                else [
                    {"name": name, "number": ""}
                    for name in tool_names
                ]
            ),
            "ng_tools_by_image": image_tools,
            "common_ng_tools": common_tools,
            "unresolved_ng_reason": unresolved_reason,
            "raw_row": row,
        })
    return records, encoding


# ---------------------------------------------------------------------------
# 画像側の走査
# ---------------------------------------------------------------------------
def vr_extract_image_timestamp(filename: str) -> str:
    stem = os.path.splitext(os.path.basename(filename))[0]
    matches = re.findall(r"(\d{15})", stem)
    return matches[0] if matches else ""


def vr_extract_image_number(filename: str):
    stem = os.path.splitext(os.path.basename(filename))[0]
    m = re.search(r"[_-]([1-4])$", stem)
    return int(m.group(1)) if m else None


def vr_scan_images(image_root: str, report=None, include_root: bool = False):
    """JPG/JPEG のみを走査し、同じ15桁タイムスタンプの _1〜_4 を1Sampleにまとめる。

    戻り値はタイムスタンプ昇順（＝時刻順）。
    """
    groups: dict[str, dict] = {}
    scanned = 0

    scan_targets = []
    if include_root:
        # 根目录图片是“未分类”，不能预设为OK。
        scan_targets.append((image_root, "", False))
    for category in ("OK", "NG", "GRAY"):
        folder = os.path.join(image_root, category)
        if os.path.isdir(folder):
            scan_targets.append((folder, category, True))

    for folder, category, recursive in scan_targets:
        iterator = os.walk(folder) if recursive else [(folder, [], os.listdir(folder))]
        for root_dir, _dirs, names in iterator:
            for name in names:
                full_path = os.path.join(root_dir, name)
                if not os.path.isfile(full_path):
                    continue
                scanned += 1
                if report is not None and scanned % 500 == 0:
                    report(f"画像走査中... {scanned}")
                ext = os.path.splitext(name)[1].lower()
                if ext not in VR_IMAGE_EXTENSIONS:
                    continue
                timestamp = vr_extract_image_timestamp(name)
                number = vr_extract_image_number(name)
                if not timestamp or number is None:
                    continue
                groups.setdefault(timestamp, {"timestamp": timestamp, "images": {}})
                groups[timestamp]["images"][number] = {
                    "path": full_path, "filename": name,
                    "category": category, "number": number,
                }

    # 15桁は YYMMDDhhmmssSSS なので、固定長文字列のソートがそのまま時刻順になる。
    result = sorted(groups.values(), key=lambda x: str(x.get("timestamp", "")))

    for group in result:
        categories = [img["category"] for img in group["images"].values()]
        if categories:
            counts: dict[str, int] = {}
            for c in categories:
                counts[c] = counts.get(c, 0) + 1
            group["category"] = max(counts.items(), key=lambda kv: kv[1])[0]
        else:
            group["category"] = ""

    return result


def vr_resolve_images_from_records(image_root: str, all_csv_records, report=None):
    """CSV/基本情報の15桁キーから画像を直接解決する高速パス。

    ``vr_scan_images`` と違いディレクトリを列挙しない。JPG/JPEGの標準命名
    ``<timestamp>_1`` ～ ``_4`` と既知の OK/NG/GRAY 配置だけを見る。
    CSVに存在しない画像まで一覧化する必要がある旧「画像のみ」モードでは
    呼び出し側が従来の ``vr_scan_images`` を使う。
    """
    if not image_root or not os.path.isdir(image_root):
        return []

    keys = sorted({
        str(rec.get("image_key", "") or "").strip()
        for records in (all_csv_records or [])
        for rec in (records or [])
        if str(rec.get("image_key", "") or "").strip()
    })
    resolver = ImagePathResolver(
        image_root,
        extensions=(".jpg", ".jpeg"),
        categories=("OK", "NG", "GRAY"),
        include_root=True,
    )
    groups = []
    for idx, key in enumerate(keys, start=1):
        resolved = resolver.resolve(key)
        if resolved.found_count:
            groups.append(resolved.as_vision_group())
        if report is not None and idx % 500 == 0:
            report(f"画像パス準備中... {idx}/{len(keys)}")
    return groups


# ---------------------------------------------------------------------------
# Sample の組み立て
# ---------------------------------------------------------------------------
def resolve_anchor_index(image_groups, wanted: str) -> int:
    """「先頭画像タイムスタンプ」から、対応する画像の位置を求める。"""
    if not image_groups:
        return 0
    wanted = (wanted or "").strip()
    if not wanted:
        return 0
    normalized = re.sub(r"\D", "", wanted)
    if len(normalized) >= 15:
        normalized = normalized[-15:]
    for i, group in enumerate(image_groups):
        if group.get("timestamp") == wanted or group.get("timestamp") == normalized:
            return i
    raise RuntimeError(
        f"指定した先頭画像のタイムスタンプが見つかりません：{wanted}\n一覧から選択するか、ファイル名に含まれる15桁のタイムスタンプを入力してください。"
    )


def build_samples(image_groups, all_csv_records, mode: str = "timestamp", anchor_timestamp: str = ""):
    """常に画像Sampleを主軸にして一覧を作る（原版と同じ方針）。

    - CSV未選択：全JPG画像Sampleを表示
    - timestamp モード：15桁タイムスタンプでCSVを引く
    - anchor_sequence モード：指定画像をCSVのNo.1に対応させ、以降は順番に対応。
      起点より前の画像も表示されるが、CSV判定は空欄になる。
    """
    samples = []
    image_sequence = sorted(image_groups, key=lambda g: str(g.get("timestamp", "")))

    anchor = 0
    if all_csv_records and mode == "anchor_sequence":
        anchor = resolve_anchor_index(image_sequence, anchor_timestamp)

    csv_lookups = []
    if all_csv_records and mode == "timestamp":
        for records in all_csv_records:
            csv_lookups.append({rec.get("image_key", ""): rec for rec in records if rec.get("image_key")})

    empty_by_image = {1: [], 2: [], 3: [], 4: []}

    for image_index, image_group in enumerate(image_sequence):
        runs = []
        for csv_idx, records in enumerate(all_csv_records):
            if mode == "timestamp":
                rec = csv_lookups[csv_idx].get(image_group.get("timestamp", ""))
            else:
                csv_row = image_index - anchor
                rec = records[csv_row] if 0 <= csv_row < len(records) else None
            runs.append({
                "timestamp": rec["timestamp"] if rec else "",
                "csv_result": rec["csv_result"] if rec else "",
                "ng_tools": rec["ng_tools"] if rec else [],
                "ng_tools_by_image": rec.get("ng_tools_by_image", dict(empty_by_image)) if rec else dict(empty_by_image),
                "common_ng_tools": rec.get("common_ng_tools", []) if rec else [],
                "unresolved_ng_reason": rec.get("unresolved_ng_reason", "") if rec else "",
                "raw_row": rec["raw_row"] if rec else [],
            })

        manual = image_group.get("category", "")
        samples.append({
            "index": image_index,
            "csv_runs": runs,
            "image_timestamp": image_group["timestamp"],
            "manual_result": manual,
            "images": image_group["images"],
            "excluded": manual == "GRAY",
            "timestamp": "",
            "csv_result": "",
            "ng_tools": [],
            "ng_tools_by_image": dict(empty_by_image),
            "common_ng_tools": [],
            "unresolved_ng_reason": "",
            "raw_row": [],
        })
    return samples


def apply_selected_csv(samples, all_csv_records, selected_index: int) -> None:
    """表示対象のCSVを切り替え、各Sampleにその回の判定を反映する。"""
    empty_by_image = {1: [], 2: [], 3: [], 4: []}
    if not all_csv_records:
        for sample in samples:
            sample.update(timestamp="", csv_result="", ng_tools=[],
                          ng_tools_by_image=dict(empty_by_image), common_ng_tools=[], raw_row=[])
        return

    idx = max(0, min(selected_index, len(all_csv_records) - 1))
    for sample in samples:
        runs = sample.get("csv_runs", [])
        run = runs[idx] if idx < len(runs) else {}
        sample["timestamp"] = run.get("timestamp", "")
        sample["csv_result"] = run.get("csv_result", "")
        sample["ng_tools"] = run.get("ng_tools", [])
        sample["ng_tools_by_image"] = run.get("ng_tools_by_image", dict(empty_by_image))
        sample["common_ng_tools"] = run.get("common_ng_tools", [])
        sample["unresolved_ng_reason"] = run.get("unresolved_ng_reason", "")
        sample["raw_row"] = run.get("raw_row", [])


# ---------------------------------------------------------------------------
# 行の状態
# ---------------------------------------------------------------------------
def row_status(sample) -> tuple[bool, bool, bool]:
    """(見逃し, 過検出, GRAY) を返す。"""
    csv_result = sample["csv_result"]
    manual_result = sample["manual_result"]
    miss = manual_result == "NG" and csv_result == "OK"
    false_alarm = manual_result == "OK" and csv_result == "NG"
    gray = manual_result == "GRAY"
    return miss, false_alarm, gray


def ng_tool_names(sample) -> list[str]:
    seen = set()
    names = []
    for tool in sample["ng_tools"]:
        name = tool["name"]
        if name not in seen:
            seen.add(name)
            names.append(name)
    return names


def row_tag(sample) -> str:
    miss, false_alarm, gray = row_status(sample)
    if miss:
        return "miss"
    if false_alarm:
        return "false"
    if gray:
        return "gray"
    return "ok"


# ---------------------------------------------------------------------------
# 統計
# ---------------------------------------------------------------------------
def accuracy_for_csv(samples, csv_index: int):
    """指定したCSVについて (有効Sample, 一致, 見逃し, 過検出, CSV NG) を返す。"""
    total = miss = false_alarm = csv_ng = match = 0
    for sample in samples:
        manual = sample.get("manual_result", "")
        if manual == "GRAY":
            continue
        runs = sample.get("csv_runs", [])
        run = runs[csv_index] if csv_index < len(runs) else {}
        result = run.get("csv_result", "")
        if manual not in ("OK", "NG") or result not in ("OK", "NG"):
            continue
        total += 1
        csv_ng += result == "NG"
        miss += manual == "NG" and result == "OK"
        false_alarm += manual == "OK" and result == "NG"
        match += manual == result
    return total, match, miss, false_alarm, csv_ng


def _pct(value, denom) -> str:
    return "0.00%" if denom == 0 else f"{value / denom * 100:.2f}%"


def calculate_statistics(samples) -> dict[str, str]:
    """統計パネルに出す文字列を、原版と同じ書式で作る。"""
    total = len(samples)
    if total == 0:
        return {}

    manual_ng = sum(1 for s in samples if s["manual_result"] == "NG")
    manual_ok = sum(1 for s in samples if s["manual_result"] == "OK")
    gray = sum(1 for s in samples if s["manual_result"] == "GRAY")
    csv_ng = sum(1 for s in samples if s["csv_result"] == "NG")
    miss = sum(1 for s in samples if s["manual_result"] == "NG" and s["csv_result"] == "OK")
    false_alarm = sum(1 for s in samples if s["manual_result"] == "OK" and s["csv_result"] == "NG")

    non_gray = [s for s in samples if s["manual_result"] != "GRAY"]
    non_gray_count = len(non_gray)
    return {
        "総Sample": f"{total}\n100.00%",
        "目視結果 NG": f"{manual_ng}\n{_pct(manual_ng, total)}",
        "VTV9000判定 NG": f"{csv_ng}\n{_pct(csv_ng, total)}",
        "見逃し": f"{miss}\n{_pct(miss, total)}",
        "過検出": f"{false_alarm}\n{_pct(false_alarm, total)}",
        "GRAY": f"{gray}\n{_pct(gray, total)}",
        "有効Sample": f"{non_gray_count}\n{_pct(non_gray_count, total)}",
        "有効Sample 見逃し": f"{miss}\n{_pct(miss, non_gray_count)}",
        "有効Sample 過検出": f"{false_alarm}\n{_pct(false_alarm, non_gray_count)}",
    }


def calculate_tool_statistics(samples) -> list[list]:
    """NGツール統計表の中身。同一Sample内の同一ツールは1回だけ数える。"""
    total_counts: dict[str, int] = {}
    non_gray_counts: dict[str, int] = {}
    total = len(samples)
    non_gray = sum(1 for s in samples if s["manual_result"] != "GRAY")

    for sample in samples:
        names = {tool["name"] for tool in sample["ng_tools"] if tool["name"]}
        for name in names:
            total_counts[name] = total_counts.get(name, 0) + 1
            if sample["manual_result"] != "GRAY":
                non_gray_counts[name] = non_gray_counts.get(name, 0) + 1

    rows = []
    for name, count in sorted(total_counts.items(), key=lambda x: (-x[1], x[0])):
        total_rate = (count / total * 100) if total else 0
        non_gray_count = non_gray_counts.get(name, 0)
        non_gray_rate = (non_gray_count / non_gray * 100) if non_gray else 0
        rows.append([name, count, f"{total_rate:.2f}%", f"{non_gray_rate:.2f}%"])
    return rows


# ---------------------------------------------------------------------------
# 判定に合わせて画像を移動
# ---------------------------------------------------------------------------
def move_sample_images(sample, image_dir: str, target_category: str) -> None:
    """1Sample分（最大4枚）を OK/NG/GRAY フォルダへ移動する。原版と同じ挙動。"""
    if target_category not in ("OK", "NG", "GRAY"):
        return

    target_folder = os.path.join(image_dir, target_category)
    os.makedirs(target_folder, exist_ok=True)

    images = sample["images"]
    for number in sorted(images.keys()):
        image_info = images[number]
        old_path = image_info["path"]
        if not os.path.isfile(old_path):
            raise FileNotFoundError(f"画像が見つかりません：{old_path}")

        new_path = os.path.join(target_folder, image_info["filename"])
        try:
            if os.path.abspath(old_path) == os.path.abspath(new_path):
                image_info["category"] = target_category
                continue
        except Exception:
            pass

        if os.path.exists(new_path):
            base, ext = os.path.splitext(new_path)
            counter = 1
            while os.path.exists(new_path):
                new_path = f"{base}_{counter}{ext}"
                counter += 1

        shutil.move(old_path, new_path)
        image_info["path"] = new_path
        image_info["category"] = target_category

    sample["manual_result"] = target_category


# ---------------------------------------------------------------------------
# 人工判定の出力・読み込み
# ---------------------------------------------------------------------------
def export_manual_csv(path: str, samples) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            "No", "CSV_Timestamp", "Image_Timestamp", "CSV_Result", "Manual_Result",
            "Miss", "False_Detection", "GRAY", "NG_Tools",
        ])
        for i, sample in enumerate(samples):
            writer.writerow([
                i + 1, sample["timestamp"], sample["image_timestamp"], sample["csv_result"],
                sample["manual_result"],
                "有" if (sample["manual_result"] == "NG" and sample["csv_result"] == "OK") else "",
                "有" if (sample["manual_result"] == "OK" and sample["csv_result"] == "NG") else "",
                "有" if sample["manual_result"] == "GRAY" else "",
                ";".join(tool["name"] for tool in sample["ng_tools"]),
            ])


def _read_manual_result_csv(path: str):
    last_error = None
    for enc in ("utf-8-sig", "cp932", "shift_jis", "utf-8"):
        try:
            with open(path, "r", encoding=enc, newline="") as f:
                return list(csv.reader(f))
        except Exception as exc:
            last_error = exc
    raise RuntimeError(f"対応する文字コードで読み込めませんでした。\n{last_error}")


def _read_manual_result_xlsx(path: str):
    try:
        import openpyxl
    except ImportError:
        raise RuntimeError("openpyxlがインストールされていません。pip install openpyxl を実行してください。")

    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb.active
    return [["" if cell.value is None else str(cell.value) for cell in row] for row in ws.iter_rows()]


def _rows_to_manual_records(rows):
    if not rows:
        raise RuntimeError("データが空です。")

    header = rows[0]

    def normalize(text):
        return vr_clean(text).lower().replace("_", "").replace(" ", "")

    norm_header = {normalize(v): i for i, v in enumerate(header)}

    def find_col(candidates):
        for c in candidates:
            key = normalize(c)
            if key in norm_header:
                return norm_header[key]
        return None

    no_idx = find_col(["No", "Sample"])
    img_ts_idx = find_col(["Image_Timestamp", "ImageTimestamp", "Image Timestamp", "Timestamp"])
    manual_idx = find_col(["Manual_Result", "ManualResult", "Manual"])

    if manual_idx is None:
        raise RuntimeError("「Manual_Result」列が見つかりません。エクスポートしたファイルの形式を確認してください。")

    records = []
    for row in rows[1:]:
        if not row or all(not vr_clean(c) for c in row):
            continue

        def get(idx):
            return vr_clean(row[idx]) if idx is not None and idx < len(row) else ""

        manual_result = get(manual_idx).upper()
        if manual_result not in ("OK", "NG", "GRAY"):
            continue

        no_text = get(no_idx)
        try:
            no = int(float(no_text)) if no_text else None
        except Exception:
            no = None

        records.append({
            "no": no,
            "image_timestamp": get(img_ts_idx),
            "manual_result": manual_result,
        })

    return records


def read_manual_result_file(path: str):
    ext = os.path.splitext(path)[1].lower()
    rows = _read_manual_result_xlsx(path) if ext in (".xlsx", ".xlsm") else _read_manual_result_csv(path)
    return _rows_to_manual_records(rows)


def apply_imported_records(samples, image_dir: str, records):
    """読み込んだ人工判定を反映し、画像も振り分ける。

    戻り値: (更新件数, 移動エラー件数, 変更されたindexの一覧)
    """
    ts_to_idx = {s["image_timestamp"]: i for i, s in enumerate(samples) if s["image_timestamp"]}
    updated = 0
    move_errors = 0
    changed: list[int] = []

    for rec in records:
        idx = None
        if rec["image_timestamp"] and rec["image_timestamp"] in ts_to_idx:
            idx = ts_to_idx[rec["image_timestamp"]]
        elif rec["no"] is not None and 1 <= rec["no"] <= len(samples):
            idx = rec["no"] - 1
        if idx is None:
            continue

        sample = samples[idx]
        if sample["manual_result"] == rec["manual_result"]:
            continue

        sample["manual_result"] = rec["manual_result"]
        sample["excluded"] = rec["manual_result"] == "GRAY"
        try:
            move_sample_images(sample, image_dir, rec["manual_result"])
        except Exception:
            move_errors += 1

        updated += 1
        changed.append(idx)

    return updated, move_errors, changed


# ---------------------------------------------------------------------------
# 読み取りロジックの確認
# ---------------------------------------------------------------------------
def timestamp_check_lines(samples, image_groups, all_csv_records, csv_names,
                          mode: str, anchor_timestamp: str) -> list[str]:
    """「CSV/画像の対応がどうなっているか」を説明する文面を作る。"""
    lines = [
        f"画像Sample：{len(image_groups)}",
        f"現在表示中のSample：{len(samples)}",
        "",
    ]
    if not all_csv_records:
        lines.append("CSV未選択：純粋な目視分類モードです。")
    elif mode == "timestamp":
        lines.append("読み込み方法：CSVの15桁のタイムスタンプと画像ファイル名のタイムスタンプを直接照合します。")
        for i, records in enumerate(all_csv_records):
            lookup = {r.get("image_key", "") for r in records}
            matched = sum(1 for g in image_groups if g.get("timestamp") in lookup)
            name = csv_names[i] if i < len(csv_names) else f"CSV{i + 1}"
            lines.append(f"{name}：CSV {len(records)} / タイムスタンプ照合 {matched} / 未照合画像 {len(image_groups) - matched}")
    else:
        anchor = resolve_anchor_index(image_groups, anchor_timestamp)
        available = len(image_groups) - anchor
        lines.append(
            f"読み込み方法：画像一覧はすべて保持し、時刻順に並べます。"
            f"CSV No.1を画像のタイムスタンプ{anchor_timestamp} に対応させ、以降は順番に読み込みます。"
        )
        lines.append(f"起点より前の画像：{anchor}（表示し、CSVは空欄） / 起点以降で対応可能な画像：{available}")
        for i, records in enumerate(all_csv_records):
            paired = min(len(records), available)
            name = csv_names[i] if i < len(csv_names) else f"CSV{i + 1}"
            lines.append(f"{name}：CSV {len(records)} / 順番に対応 {paired} / 件数差 {len(records) - available:+d}")
    return lines
