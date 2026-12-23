# -*- coding: utf-8 -*-
"""画像の振り分けと、CSV＋対応画像のZIP作成。原版【模块02】から移植。

どちらもファイル操作だけで画面には触れないので、UIから切り離してある。
バックグラウンドで走らせられるよう、進捗は report(text) で報告する。
"""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import time
import zipfile

from core.csv_utils import apply_palette_block_reverse, parse_machine_records_from_csv
from core.image_resolver import ImagePathResolver

from .analysis import AnalysisConfig

__all__ = ["sort_images_by_judgment", "collect_matched_images_for_run", "create_run_zips"]


# ---------------------------------------------------------------------------
# OK / NG / GRAY への振り分け
# ---------------------------------------------------------------------------
def _resolve_collision(dest_path: str) -> str:
    """移動先に同名ファイルがあれば連番を付ける。"""
    if not os.path.exists(dest_path):
        return dest_path
    base, ext = os.path.splitext(dest_path)
    idx = 1
    while True:
        candidate = f"{base}_{idx:03d}{ext}"
        if not os.path.exists(candidate):
            return candidate
        idx += 1


def _sort_one_image(image_root: str, src_path: str, judge: str, move: bool):
    """1枚を正しい判定フォルダへ移動/コピーする。

    OK/NG/GRAY の3フォルダに同名ファイルが散らばっていても、
    正しい場所以外は削除して1つに集約する。（原版と同じ）
    戻り値: "processed" / "skipped" / ("error", メッセージ)
    """
    basename = os.path.basename(src_path)
    dest_dir = os.path.join(image_root, judge)
    dest_path = os.path.join(dest_dir, basename)

    try:
        src_abs = os.path.abspath(src_path)
    except Exception:
        src_abs = src_path
    try:
        dest_abs = os.path.abspath(dest_path)
    except Exception:
        dest_abs = dest_path

    already_at_dest = False
    stale_paths = []
    for folder in ("OK", "NG", "GRAY"):
        candidate = os.path.join(image_root, folder, basename)
        if not os.path.isfile(candidate):
            continue
        try:
            cand_abs = os.path.abspath(candidate)
        except Exception:
            cand_abs = candidate
        if cand_abs == dest_abs:
            already_at_dest = True
        else:
            stale_paths.append(candidate)

    if already_at_dest:
        for stale in stale_paths:
            try:
                os.remove(stale)
            except Exception:
                pass
        return "skipped"

    if not os.path.isfile(src_path):
        return "skipped"
    if src_abs == dest_abs:
        return "skipped"

    try:
        os.makedirs(dest_dir, exist_ok=True)
        final_dest = _resolve_collision(dest_path)
        if move:
            shutil.move(src_path, final_dest)
        else:
            shutil.copy2(src_path, final_dest)
    except Exception as exc:
        return ("error", f"{basename}: {exc}")

    for stale in stale_paths:
        try:
            os.remove(stale)
        except Exception:
            pass

    return "processed"


def sort_images_by_judgment(details, config: AnalysisConfig, move: bool, report=None):
    """明細の判定（各回の機械判定＋行単位のGRAY設定）に従って画像を仕分ける。

    戻り値: (処理件数, スキップ件数, エラー件数, エラー内容)
    """
    def say(text: str) -> None:
        if report is not None:
            report(text)

    n = len(details[0]["machine"]) if details else 0

    image_roots = []
    for run_idx in range(n):
        image_root = config.runs[run_idx].image_dir.strip() if run_idx < len(config.runs) else ""
        if image_root and os.path.isdir(image_root):
            for folder in ("OK", "NG", "GRAY"):
                os.makedirs(os.path.join(image_root, folder), exist_ok=True)
        image_roots.append(image_root)

    total_files = sum(sum(1 for p in paths if p) for d in details for paths in d.get("images", []))
    done_files = 0
    processed = skipped = errors = 0
    error_lines: list[str] = []

    for d in details:
        judge_override = "GRAY" if d["gray"] else None
        for run_idx, paths in enumerate(d.get("images", [])):
            if run_idx >= n:
                break

            image_root = image_roots[run_idx]
            judge = judge_override
            if judge is None:
                judge = d["machine"][run_idx] if run_idx < len(d["machine"]) else "OK"
                if judge not in ("OK", "NG"):
                    judge = "OK"

            for src_path in paths:
                if not src_path:
                    continue
                done_files += 1
                if done_files % 20 == 0 or done_files == total_files:
                    say(f"処理中... {done_files}/{total_files}")

                if not image_root:
                    skipped += 1
                    continue

                result = _sort_one_image(image_root, src_path, judge, move)
                if result == "processed":
                    processed += 1
                elif result == "skipped":
                    skipped += 1
                else:
                    errors += 1
                    error_lines.append(result[1])

    return processed, skipped, errors, error_lines


# ---------------------------------------------------------------------------
# ZIP作成
# ---------------------------------------------------------------------------
def _zip_safe_name(text) -> str:
    value = re.sub(r'[\\/:*?"<>|]', "_", str(text).strip())
    return value or "未設定"


def _zip_unique_arcname(used: set, folder: str, filename: str) -> str:
    base = os.path.join(folder, filename).replace("\\", "/")
    if base not in used:
        used.add(base)
        return base
    stem, ext = os.path.splitext(base)
    index = 1
    while f"{stem}_{index:03d}{ext}" in used:
        index += 1
    result = f"{stem}_{index:03d}{ext}"
    used.add(result)
    return result


def collect_matched_images_for_run(config: AnalysisConfig, run_index: int, source_kind: str = "report"):
    """CSV内の有効検査行のタイムスタンプと一致する画像だけを集める。"""
    run = config.runs[run_index]
    records = parse_machine_records_from_csv(run.csv.strip())
    if run.reverse:
        try:
            block_size = int(config.block_size.strip())
            max_rows = int(config.max_rows.strip())
        except Exception:
            from core.constants import DEFAULT_BLOCK_SIZE, DEFAULT_MAX_ROWS

            block_size, max_rows = DEFAULT_BLOCK_SIZE, DEFAULT_MAX_ROWS
        records = apply_palette_block_reverse(records, block_size, max_rows)

    display_root = run.image_dir.strip()
    report_root = run.effective_report_dir()
    if source_kind == "display":
        roots = [("表示画像", display_root)]
    elif source_kind == "both":
        roots = [("表示画像", display_root), ("レポート原画像", report_root)]
    else:
        roots = [("レポート原画像", report_root)]

    matched = []
    missing_keys = []
    duplicate_guard = set()
    for folder_label, root in roots:
        if not root or not os.path.isdir(root):
            continue
        # CSVの15桁キーから直接 <key>_1～_4 を解決する。全画像走査はしない。
        resolver = ImagePathResolver(root)
        for record in records:
            key = record.get("image_key", "")
            resolved = resolver.resolve(key) if key else None
            paths = [p for p in (resolved.paths if resolved else ()) if p]
            if not paths:
                missing_keys.append((folder_label, record.get("date", ""), key))
                continue
            for path in paths:
                identity = (folder_label, os.path.abspath(path))
                if identity in duplicate_guard:
                    continue
                duplicate_guard.add(identity)
                matched.append((folder_label, path, record.get("date", ""), key))
    return records, matched, missing_keys


def create_run_zips(config: AnalysisConfig, selected_indices, source_kind: str,
                    out_dir: str, include_manifest: bool, report=None) -> list[str]:
    """選択した各回について、CSV1個＋一致する画像だけをZIPにまとめる。"""
    def say(text: str) -> None:
        if report is not None:
            report(text)

    timestamp = time.strftime("%Y%m%d_%H%M%S")
    model = _zip_safe_name(config.machine_model.strip() or "機種未設定")
    side = _zip_safe_name(config.inspection_side)
    results = []

    for order, run_index in enumerate(selected_indices, start=1):
        run = config.runs[run_index]
        csv_path = run.csv.strip()
        if not csv_path or not os.path.isfile(csv_path):
            results.append(f"第{run_index + 1}回：CSV未設定のためスキップ")
            continue

        say(f"第{run_index + 1}回を照合・圧縮中... ({order}/{len(selected_indices)})")
        records, matches, missing = collect_matched_images_for_run(config, run_index, source_kind)

        csv_stem = _zip_safe_name(os.path.splitext(os.path.basename(csv_path))[0])
        zip_name = f"第{run_index + 1}回_{model}_{side}_{csv_stem}_{timestamp}.zip"
        zip_path = os.path.join(out_dir, zip_name)

        used: set = set()
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.write(csv_path, arcname=_zip_unique_arcname(used, "CSV", os.path.basename(csv_path)))

            manifest_rows = [["Run", "CSV_Timestamp", "Image_Key", "Image_Source", "Image_File", "Status"]]
            matched_keys = set()
            for folder_label, path, date_text, key in matches:
                matched_keys.add((folder_label, key))
                arc = _zip_unique_arcname(used, os.path.join("Images", folder_label), os.path.basename(path))
                zf.write(path, arcname=arc)
                manifest_rows.append([run_index + 1, date_text, key, folder_label, os.path.basename(path), "MATCH"])
            for folder_label, date_text, key in missing:
                if (folder_label, key) in matched_keys:
                    continue
                manifest_rows.append([run_index + 1, date_text, key, folder_label, "", "IMAGE_NOT_FOUND"])

            if include_manifest:
                buf = io.StringIO(newline="")
                csv.writer(buf, lineterminator="\n").writerows(manifest_rows)
                zf.writestr("manifest.csv", buf.getvalue().encode("utf-8-sig"))

            summary = (
                f"第{run_index + 1}回\nCSV: {os.path.basename(csv_path)}\n"
                f"CSV有効行: {len(records)}\n一致画像: {len(matches)}\n"
                f"画像未検出タイムスタンプ: {len({(x[0], x[2]) for x in missing})}\n"
                f"画像ソース: {source_kind}\n"
            )
            zf.writestr("README.txt", summary.encode("utf-8-sig"))

        results.append(f"第{run_index + 1}回：画像{len(matches)}枚  →  {zip_path}")

    say("ZIP作成完了")
    return results
