# -*- coding: utf-8 -*-
"""CSVの読み書きと同期修正（原版【模块11】の csv_manager.py / correction.py 相当）。

画面には依存しない。出力の中身・ファイル名は原版と同じ。

Qt版で足したところ
------------------
process_all_csvs() に report / cancelled を渡せるようにした。
UI側から進捗を出したり「停止」できるようにするためで、
渡さなければ原版と全く同じ挙動になる。
"""

from __future__ import annotations

import csv
import os
import time

__all__ = [
    "X_COLUMN_CANDIDATES", "Y_COLUMN_CANDIDATES",
    "read_csv_file", "count_csv_rows", "write_csv_file", "find_column", "find_xy_columns",
    "build_row_probe_map", "build_row_probe_map_from_xy",
    "filter_and_correct_csv", "process_all_csvs", "write_failure_log",
]

# 実CSVを未確認のため、代表的そうな候補名を列挙している。
# 実データを確認した後、ここを合わせて調整する。
X_COLUMN_CANDIDATES = ("X", "PalletX", "Pallet_X", "Col", "Column")
Y_COLUMN_CANDIDATES = ("Y", "PalletY", "Pallet_Y", "Row")


def read_csv_file(path: str, has_header: bool = False):
    """複数の文字コードを試してCSVを読み込む。

    このツールが扱うPallet拍照CSVにはヘッダー行が無い（どの行も1件分の
    データ行）ことが確認されているため、既定は has_header=False。

    日本語(cp932/shift_jis)・中国語(gb18030)・UTF-8系を順に試す。
    どれも失敗したら最後に cp932 + errors="replace" で、文字化けを
    許容してでも読み込む（本ツールは各行の文字内容を解釈せず、
    行数・行順だけをProbe追跡に使うため、追跡ロジックには影響しない）。

    戻り値: (header, rows, encoding)
    """
    encodings = ("utf-8-sig", "cp932", "shift_jis", "gb18030", "utf-8")
    last_error = None
    for enc in encodings:
        try:
            with open(path, "r", encoding=enc, newline="") as f:
                all_rows = list(csv.reader(f))
            if not all_rows:
                raise ValueError("CSVが空です。")
            if has_header:
                return all_rows[0], all_rows[1:], enc
            return [], all_rows, enc
        except (UnicodeDecodeError, UnicodeError) as exc:
            last_error = exc
            continue

    # 最終フォールバック: 文字化けを許容してでも読み込む（行数・行順は保たれる）
    try:
        with open(path, "r", encoding="cp932", errors="replace", newline="") as f:
            all_rows = list(csv.reader(f))
        if all_rows:
            fallback_label = "cp932(一部文字化けの可能性あり)"
            if has_header:
                return all_rows[0], all_rows[1:], fallback_label
            return [], all_rows, fallback_label
    except Exception:
        pass

    raise RuntimeError(
        "対応する文字コード（UTF-8 / CP932 / Shift-JIS / GB18030）のいずれでも"
        f"CSVを読み込めませんでした。\nファイル: {path}\n{last_error}")


def count_csv_rows(path: str):
    """CSVを全行保持せず行数だけ数える。戻り値は (rows, encoding)。"""
    from core.csv_utils import detect_encoding
    encoding = detect_encoding(path)
    count = 0
    with open(path, "r", encoding=encoding, newline="") as f:
        for _row in csv.reader(f):
            count += 1
    if count <= 0:
        raise ValueError("CSVが空です。")
    return count, encoding


def write_csv_file(path: str, header, rows, encoding: str = "utf-8-sig") -> None:
    """CSVを書き出す。header が空リストなら見出し行を書かない。

    上書き先は常に Corrected/ 配下など「新しい出力先」であるべきで、
    ユーザーの元データを上書きしてはならない（呼び出し側の責任）。
    """
    # フォールバックのラベルはそのままでは encoding 名として使えない
    if "(" in encoding:
        encoding = encoding.split("(")[0]

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding=encoding, newline="") as f:
        writer = csv.writer(f)
        if header:
            writer.writerow(header)
        writer.writerows(rows)


def find_column(header, candidates):
    """ヘッダーから候補名に一致する列の位置を探す（表記ゆれを吸収）。無ければ None。"""

    def norm(s):
        return str(s).strip().lower().replace("_", "").replace(" ", "")

    normalized = {norm(h): i for i, h in enumerate(header)}
    for cand in candidates:
        key = norm(cand)
        if key in normalized:
            return normalized[key]
    return None


def find_xy_columns(header):
    """ヘッダーからX列・Y列らしきものを自動識別する。無ければ (None, None)。"""
    return (find_column(header, X_COLUMN_CANDIDATES),
            find_column(header, Y_COLUMN_CANDIDATES))


def build_row_probe_map(tracker, round_no: int, row_count: int) -> dict:
    """行番号(0-based) -> Probe_ID の対応表。

    そのラウンドのCSVの行順が、ラウンド開始時点の current_sequence
    （＝前ラウンドまでの圧縮結果）と1対1に対応している場合に使う。
    """
    return {row_index: tracker.probe_id_for_csv_row(round_no, row_index)
            for row_index in range(row_count)}


def build_row_probe_map_from_xy(header, rows, tracker, round_no: int, flipped: bool,
                                x_col=None, y_col=None) -> dict:
    """行ごとに明示的なX/Y列を持つCSV用の対応表（代替方式）。

    各行自身のX/Y座標を、そのラウンド"開始時点"のPallet状態
    （round_start_sequence、flipped込み）でProbe_IDへ変換する。
    行順・行数がラウンドごとに変わらない前提を置かないため、
    「各CSVが固定行数を持ち、X/Y列で物理位置を示す」構造にも対応できる。
    """
    if x_col is None or y_col is None:
        auto_x, auto_y = find_xy_columns(header)
        x_col = x_col if x_col is not None else auto_x
        y_col = y_col if y_col is not None else auto_y

    if x_col is None or y_col is None:
        raise RuntimeError(
            "X/Y列が見つかりません。header内の実際の列名を確認し、"
            "X_COLUMN_CANDIDATES / Y_COLUMN_CANDIDATES を実データに合わせるか、"
            "x_col/y_col を明示的に指定してください。")

    mapping = {}
    for row_index, row in enumerate(rows):
        try:
            x = int(float(row[x_col]))
            y = int(float(row[y_col]))
        except (ValueError, IndexError):
            mapping[row_index] = None
            continue
        mapping[row_index] = tracker.probe_id_at_physical_for_round(round_no, x, y, flipped)
    return mapping


def filter_and_correct_csv(header, rows, row_probe_map, keep_probe_ids, tracker,
                           correct_xy: bool = True):
    """keep_probe_ids に含まれる行だけを残し、X/Y列があれば基準位置へ直す。

    戻り値: (new_rows, 削除行数, 修正行数)
    """
    x_idx, y_idx = (None, None)
    if correct_xy:
        x_idx, y_idx = find_xy_columns(header)

    new_rows = []
    removed = 0
    corrected = 0

    for row_index, row in enumerate(rows):
        probe_id = row_probe_map.get(row_index)
        if probe_id is None or probe_id not in keep_probe_ids:
            removed += 1
            continue

        row_out = list(row)
        if x_idx is not None or y_idx is not None:
            base = tracker.probes[probe_id]
            if x_idx is not None and x_idx < len(row_out):
                if str(row_out[x_idx]) != str(base["base_x"]):
                    corrected += 1
                row_out[x_idx] = base["base_x"]
            if y_idx is not None and y_idx < len(row_out):
                row_out[y_idx] = base["base_y"]

        new_rows.append(row_out)

    return new_rows, removed, corrected


def process_all_csvs(csv_paths: dict, tracker, output_dir: str, correct_xy: bool = True,
                     report=None, cancelled=None) -> dict:
    """CSVをまとめて読み込み、同期削除・座標修正した結果を output_dir へ書き出す。

    csv_paths: {1: path1, 2: path2, ..., tracker.csv_count: pathN}

    書き込みを始める前に、全ラウンド分の行数がそのラウンド開始時点の
    Probe数と一致しているかを先に検証する。1つでも不一致があれば、
    どのファイルも書き込まずにエラーにする（出力が中途半端な状態で
    フォルダに残るのを防ぐ）。

    report / cancelled はQt版で足した任意引数（渡さなければ原版と同じ）。
    """

    def say(text):
        if report is not None:
            report(text)

    def stop_requested() -> bool:
        return bool(cancelled() if callable(cancelled) else cancelled)

    keep_probe_ids, failed_probe_ids = tracker.compute_keep_and_failed()

    csv_count = tracker.csv_count
    round_range = tuple(range(1, csv_count + 1))
    round_names = {r: f"第{r}次" for r in round_range}
    # 出力一式（CSV群 + failure_log）が同一実行だと分かるよう、
    # 全て同じタイムスタンプを付ける
    export_timestamp = time.strftime("%Y%m%d_%H%M%S")

    # ---- 事前検証: 全CSVの行数が期待値と一致するか ----
    loaded = {}
    mismatches = []
    for round_no in round_range:
        if stop_requested():
            raise RuntimeError("処理を中止しました。")
        path = csv_paths[round_no]
        say(f"{round_names[round_no]} を読み込み中...")
        try:
            header, rows, encoding = read_csv_file(path)
        except Exception as exc:
            raise RuntimeError(
                f"{round_names[round_no]}のCSV（{os.path.basename(path)}）の"
                f"読み込みに失敗しました。\n{exc}") from exc

        expected = len(tracker.round_start_sequence.get(round_no, []))
        loaded[round_no] = (header, rows, encoding)
        if len(rows) != expected:
            mismatches.append(
                f"  {round_names[round_no]} ({os.path.basename(path)}): "
                f"実際={len(rows)}行, 期待={expected}行"
                f"（そのラウンド開始時点で存在するはずのProbe数）")

    if mismatches:
        raise ValueError(
            "CSVの行数が、そのラウンド開始時点のProbe数と一致しません。"
            "行の並び順が「そのラウンド開始時点のPallet上の並び」と対応している"
            "必要があります。ファイルの取り違えや、ラウンドの進め方に誤りがないか"
            "確認してください。\n\n" + "\n".join(mismatches))

    os.makedirs(output_dir, exist_ok=True)

    results = {}
    for round_no in round_range:
        if stop_requested():
            raise RuntimeError("処理を中止しました。")
        path = csv_paths[round_no]
        header, rows, encoding = loaded[round_no]
        say(f"{round_names[round_no]} を修正中...")

        row_probe_map = build_row_probe_map(tracker, round_no, len(rows))
        new_rows, removed, corrected = filter_and_correct_csv(
            header, rows, row_probe_map, keep_probe_ids, tracker, correct_xy=correct_xy)

        out_name = f"{round_names[round_no]}_修正_{export_timestamp}.csv"
        out_path = os.path.join(output_dir, out_name)
        write_csv_file(out_path, header, new_rows, encoding=encoding)

        results[round_no] = {
            "input_path": path,
            "output_path": out_path,
            "input_rows": len(rows),
            "output_rows": len(new_rows),
            "removed_rows": removed,
            "corrected_rows": corrected,
            "encoding": encoding,
        }

    failure_log_path = os.path.join(output_dir, f"failure_log_{export_timestamp}.csv")
    write_failure_log(failure_log_path, tracker.failures)
    say("出力完了")

    return {
        "keep_probe_ids": keep_probe_ids,
        "failed_probe_ids": failed_probe_ids,
        "csv_results": results,
        "failure_log_path": failure_log_path,
    }


def write_failure_log(path: str, failures) -> None:
    header = ["Round", "X", "Y", "Probe_ID"]
    rows = [[f["round"], f["x"], f["y"], f["probe_id"]] for f in failures]
    write_csv_file(path, header, rows, encoding="utf-8-sig")
