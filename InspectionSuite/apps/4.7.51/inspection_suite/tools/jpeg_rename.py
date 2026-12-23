# -*- coding: utf-8 -*-
"""画像変換・リネーム（原版【模块05】の移植）。

元画像の形式を維持したリネーム、またはJPEG変換を行い、検査機の命名規則に合わせて
「<連番>_<サフィックス>.<拡張子>」へ保存する。
圧縮ファイル（.zii/.ziq/.zit/.zip）を直接指定して、中の imp/img フォルダを
自動で探すところまで原版と同じ。

命名規則・衝突処理・JPEG保存オプションは原版の動作を維持する。
元画像形式を選ぶと画像データを再圧縮せずにコピーする。

Qt版で良くなったところ
----------------------
* 変換はバックグラウンドで走り、実行中でも画面が固まらない／停止が効く
* フォルダ / ZIP の読込後に原画像と選択した出力形式を自動でプレビューする
* 設定と開始 / 停止操作は1か所へ集約し、画像は下部に常時表示する
"""

from __future__ import annotations

import os
import io
import hashlib
import re
import shutil
import tempfile
import time
import zipfile

from PySide6.QtCore import Qt, QCoreApplication, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QSplitter,
    QProgressDialog,
    QProgressBar,
    QPushButton,
    QSlider,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.responsive_layout import FlowLayout, constrain_combo
from core import lazy
from core.settings import JsonStore
from core.toolbase import ToolTab, run_standalone
from core.widgets import LogPanel, PathRow, SectionBox, error, hint_label, info, warn
from core.worker import BackgroundTask

__all__ = ["JpegRenameTool"]

# 圧縮ファイルの中で画像が入っていそうなフォルダ名（原版と同じ）
ZII_SOURCE_FOLDER_NAMES = ("imp", "img")

SOURCE_EXTS = [".bmp", ".png", ".tif", ".tiff", ".gif", ".webp", ".jpeg", ".jpg"]


# ---------------------------------------------------------------------------
# ロジック（原版からそのまま移植）
# ---------------------------------------------------------------------------
def find_candidate_source_folders(extract_root: str):
    """展開先の中から、画像が入っていそうなフォルダを探す。

    ZII_SOURCE_FOLDER_NAMES の順に見て、最初に見つかった名前のグループを返す。
    """
    found = {name: [] for name in ZII_SOURCE_FOLDER_NAMES}
    for root_dir, dirs, _files in os.walk(extract_root):
        for d in dirs:
            low = d.lower()
            if low in found:
                found[low].append(os.path.join(root_dir, d))

    for name in ZII_SOURCE_FOLDER_NAMES:
        if found[name]:
            return name, found[name]
    return None, []


def normalize_ext(text) -> str | None:
    s = str(text).strip().lower()
    if not s:
        return None
    if not s.startswith("."):
        s = "." + s
    if not re.fullmatch(r"\.[0-9a-z]+", s):
        return None
    return s


def build_new_name(source_path: str, output_format: str = "jpeg") -> str | None:
    """「..._<サフィックス>_<連番>.<元拡張子>」を連番とサフィックスの名前にする。

    JPEGを選んだ場合は .jpg、元画像形式を選んだ場合は元の拡張子を保つ。
    命名ルールに合わないファイルは None を返す。
    """
    base = os.path.basename(source_path)
    stem, source_ext = os.path.splitext(base)
    parts = stem.split("_")
    if len(parts) < 3:
        return None

    suffix = parts[-2]
    serial = parts[-1]
    if not re.fullmatch(r"[0-9A-Za-z]+", suffix):
        return None
    if not re.fullmatch(r"[0-9]+", serial):
        return None
    if suffix.isdigit():
        suffix = str(int(suffix))

    extension = source_ext if output_format == "original" else ".jpg"
    return f"{serial}_{suffix}{extension}"


def group_capture_images(image_names: list[str]) -> list[dict]:
    """Group inspection views 1–4 by their shared capture number and folder."""
    groups: dict[tuple[str, str], dict] = {}
    for name in image_names:
        stem = os.path.splitext(os.path.basename(name))[0]
        parts = stem.split("_")
        if len(parts) < 3:
            continue
        view_text, serial = parts[-2], parts[-1]
        if not view_text.isdigit() or not serial.isdigit():
            continue
        view = int(view_text)
        if view not in (1, 2, 3, 4):
            continue
        prefix = "_".join(parts[:-2])
        parent = os.path.dirname(name).replace("\\", "/")
        key = (parent.casefold(), prefix.casefold(), serial)
        group = groups.setdefault(key, {
            "serial": serial, "prefix": prefix, "parent": parent, "views": {}, "duplicates": set(),
        })
        if view in group["views"]:
            group["duplicates"].add(view)
        else:
            group["views"][view] = name

    result = []
    for group in groups.values():
        group["complete"] = set(group["views"]) == {1, 2, 3, 4} and not group["duplicates"]
        result.append(group)
    return sorted(result, key=lambda item: (item["parent"].casefold(), item["prefix"].casefold(), item["serial"]))


def composite_output_name(group: dict) -> str:
    prefix = re.sub(r"[^A-Za-z0-9_-]+", "_", group.get("prefix", "")).strip("_-")
    if not prefix:
        digest = hashlib.sha1(group.get("prefix", "").encode("utf-8")).hexdigest()[:8]
        prefix = f"set_{digest}"
    return f"{group['serial']}_{prefix}_composite.png"


def _read_image_bytes(source: str, name: str, is_archive: bool) -> bytes:
    if is_archive:
        with zipfile.ZipFile(source) as archive:
            return archive.read(name)
    with open(name, "rb") as image_file:
        return image_file.read()


def _oriented_image_size(data: bytes) -> tuple[int, int]:
    if not lazy.ensure_pillow():
        raise RuntimeError("Pillowがインストールされていません。")
    with lazy.Image.open(io.BytesIO(data)) as opened:
        return lazy.ImageOps.exif_transpose(opened).size


def _decode_composite_source(data: bytes):
    """Decode one source at a time and flatten transparency against white."""
    Image = lazy.Image
    with Image.open(io.BytesIO(data)) as opened:
        oriented = lazy.ImageOps.exif_transpose(opened)
        rgba = oriented.convert("RGBA")
        flattened = Image.new("RGB", rgba.size, "white")
        flattened.paste(rgba, mask=rgba.getchannel("A"))
        return flattened


def composite_worker(report, source, is_archive, groups, output_dir, options):
    """Save complete capture groups as full-resolution 2×2 PNG images."""
    start = time.time()
    done = converted = skipped = failed = 0
    logs: list[str] = []

    def log(line: str) -> None:
        if len(logs) < 500:
            logs.append(line)

    archive = zipfile.ZipFile(source) if is_archive else None
    try:
        for group in groups:
            if report.cancelled:
                log("ユーザー操作で停止しました")
                break
            done += 1
            if not group["complete"]:
                skipped += 1
                missing = sorted({1, 2, 3, 4} - set(group["views"]))
                details = []
                if missing:
                    details.append("不足=" + ",".join(map(str, missing)))
                if group["duplicates"]:
                    details.append("重複=" + ",".join(map(str, sorted(group["duplicates"]))))
                log(f"スキップ（4枚セット不完全: {'; '.join(details)}）: {group['serial']}")
                report(f"{done}/{len(groups)}  成功{converted} スキップ{skipped} エラー{failed}")
                continue

            names = [group["views"][view] for view in (1, 2, 3, 4)]
            try:
                dimensions = []
                for name in names:
                    if archive is not None:
                        data = archive.read(name)
                    else:
                        with open(name, "rb") as image_file:
                            data = image_file.read()
                    dimensions.append(_oriented_image_size(data))
                cell_width = max(width for width, _height in dimensions)
                cell_height = max(height for _width, height in dimensions)
                combined = lazy.Image.new("RGB", (cell_width * 2, cell_height * 2), "white")
                for index, name in enumerate(names):
                    if archive is not None:
                        data = archive.read(name)
                    else:
                        with open(name, "rb") as image_file:
                            data = image_file.read()
                    image = _decode_composite_source(data)
                    x = (index % 2) * cell_width + (cell_width - image.width) // 2
                    y = (index // 2) * cell_height + (cell_height - image.height) // 2
                    combined.paste(image, (x, y))
                    image.close()
                out_parent = os.path.join(output_dir, group.get("relative_dir", ""))
                os.makedirs(out_parent, exist_ok=True)
                filename = composite_output_name(group)
                out_path, should_skip = resolve_collision(
                    os.path.join(out_parent, filename), options["overwrite_mode"])
                if should_skip:
                    skipped += 1
                    log(f"スキップ（既存ファイルあり）: {out_path}")
                else:
                    combined.save(out_path, format="PNG", optimize=True)
                    if options["delete_source"] and not is_archive:
                        for name in names:
                            os.remove(name)
                    converted += 1
            except Exception as exc:
                failed += 1
                log(f"エラー: {group['serial']} ({exc})")
            report(f"{done}/{len(groups)}  成功{converted} スキップ{skipped} エラー{failed}")
    finally:
        if archive is not None:
            archive.close()
    return {"done": done, "total": len(groups), "converted": converted,
            "skipped": skipped, "failed": failed, "elapsed": time.time() - start,
            "stopped": report.cancelled, "logs": logs}


def _write_output_image(source, out_path: str, options: dict, log, source_label: str) -> None:
    """Copy original image bytes or encode as JPEG according to the selected output format."""
    output_format = options.get("output_format", "jpeg")
    if output_format == "original":
        if isinstance(source, (str, os.PathLike)):
            shutil.copy2(source, out_path)
        else:
            with open(out_path, "wb") as destination:
                shutil.copyfileobj(source, destination)
        return
    if output_format != "jpeg":
        raise ValueError(f"Unsupported output format: {output_format}")
    if not lazy.ensure_pillow():
        raise RuntimeError("Pillowがインストールされていません。")

    Image = lazy.Image
    with Image.open(source) as image:
        exif_bytes = None
        if options.get("preserve_exif", True):
            try:
                exif = image.getexif()
                if exif:
                    exif[0xA002] = image.width
                    exif[0xA003] = image.height
                    exif_bytes = exif.tobytes()
            except Exception as exif_exc:
                log(f"EXIF保持に失敗（EXIFなしで保存）: {source_label} ({exif_exc})")

        if image.mode not in ("RGB", "L"):
            if "A" in image.mode:
                background = Image.new("RGB", image.size, (255, 255, 255))
                background.paste(image, mask=image.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")

        save_kwargs = {
            "format": "JPEG",
            "quality": options["quality"],
            "optimize": options["optimize"],
            "progressive": options["progressive"],
            "subsampling": options["subsampling"],
            "dct_method": "int",
        }
        if exif_bytes is not None:
            save_kwargs["exif"] = exif_bytes
        try:
            image.save(out_path, **save_kwargs)
        except TypeError as dct_exc:
            fallback = dict(save_kwargs)
            fallback.pop("dct_method", None)
            image.save(out_path, **fallback)
            log(f"注意: dct_method 未対応のため既定値で保存: {source_label} ({dct_exc})")


def convert_worker(report, files, source_dir, output_dir, options):
    """複数選択画像を、選択された形式で保存しながらリネームする。"""
    start = time.time()
    done = converted = skipped = failed = 0
    logs: list[str] = []

    def log(line: str) -> None:
        if len(logs) < 500:
            logs.append(line)

    total = len(files)
    for source_path in files:
        if report.cancelled:
            log("ユーザー操作で停止しました")
            break
        done += 1
        new_name = build_new_name(source_path, options.get("output_format", "jpeg"))
        if new_name is None:
            skipped += 1
            log(f"スキップ（名前ルール不一致）: {source_path}")
            if done % 10 == 0:
                report(f"{done}/{total}  成功{converted} スキップ{skipped} エラー{failed}")
            continue

        rel_parent = os.path.relpath(os.path.dirname(source_path), source_dir)
        if rel_parent == ".":
            rel_parent = ""
        out_parent = os.path.join(output_dir, rel_parent)
        os.makedirs(out_parent, exist_ok=True)
        out_path, should_skip = resolve_collision(
            os.path.join(out_parent, new_name), options["overwrite_mode"])
        if should_skip:
            skipped += 1
            log(f"スキップ（既存ファイルあり）: {out_path}")
            if done % 10 == 0:
                report(f"{done}/{total}  成功{converted} スキップ{skipped} エラー{failed}")
            continue

        try:
            _write_output_image(source_path, out_path, options, log, source_path)
            if options["delete_source"]:
                os.remove(source_path)
            converted += 1
        except Exception as exc:
            failed += 1
            log(f"エラー: {source_path} ({exc})")

        if done % 10 == 0 or done == total:
            report(f"{done}/{total}  成功{converted} スキップ{skipped} エラー{failed}")

    return {
        "done": done, "total": total, "converted": converted,
        "skipped": skipped, "failed": failed,
        "elapsed": time.time() - start, "stopped": report.cancelled, "logs": logs,
    }


def resolve_collision(out_path: str, mode: str):
    """出力先に同名がある場合の扱い。戻り値は (実際のパス, スキップするか)。"""
    if not os.path.exists(out_path):
        return out_path, False
    if mode == "overwrite":
        return out_path, False
    if mode == "skip":
        return out_path, True

    base, ext = os.path.splitext(out_path)
    idx = 1
    while True:
        candidate = f"{base}_{idx:03d}{ext}"
        if not os.path.exists(candidate):
            return candidate, False
        idx += 1


def subsampling_value(text: str) -> int:
    return {"4:4:4": 0, "4:2:2": 1, "4:2:0": 2}.get(text, 2)


def collect_source_files(source_dir: str, recursive: bool, ext: str) -> list[str]:
    files = []
    ext_lower = ext.lower()
    if recursive:
        for root_dir, _dirs, names in os.walk(source_dir):
            for name in names:
                if name.lower().endswith(ext_lower):
                    files.append(os.path.join(root_dir, name))
    else:
        for name in os.listdir(source_dir):
            full_path = os.path.join(source_dir, name)
            if os.path.isfile(full_path) and name.lower().endswith(ext_lower):
                files.append(full_path)
    files.sort()
    return files


def preview_image_in_folder(folder: str) -> tuple[str, int]:
    """フォルダ内の最初の画像と、画像ファイルのおおよその件数を返す。"""
    first = ""
    count = 0
    for root_dir, _dirs, names in os.walk(folder):
        for name in sorted(names):
            if os.path.splitext(name)[1].lower() in SOURCE_EXTS:
                count += 1
                if not first:
                    first = os.path.join(root_dir, name)
    return first, count


def pixmap_from_image(path: str, max_size: int = 360) -> QPixmap | None:
    """Pillowで各種形式を読み、プレビュー用Pixmapにする。"""
    if not lazy.ensure_pillow():
        return None
    try:
        with lazy.Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((max_size, max_size))
            raw = im.tobytes("raw", "RGB")
            image = QImage(raw, im.width, im.height, im.width * 3,
                           QImage.Format_RGB888).copy()
        return QPixmap.fromImage(image)
    except Exception:
        return None


def pixmap_from_bytes(data: bytes, max_size: int = 420) -> QPixmap | None:
    """解凍せず、ZIP内から読み出した1枚だけを縮小プレビューする。"""
    if not lazy.ensure_pillow():
        return None
    try:
        with lazy.Image.open(io.BytesIO(data)) as im:
            im = im.convert("RGB")
            im.thumbnail((max_size, max_size))
            raw = im.tobytes("raw", "RGB")
            image = QImage(raw, im.width, im.height, im.width * 3,
                           QImage.Format_RGB888).copy()
        return QPixmap.fromImage(image)
    except Exception:
        return None


def inspect_archive(archive_path: str) -> tuple[list[str], list[zipfile.ZipInfo], dict[str, int]]:
    """ZIPの目録だけを読み、画像一覧と imp/img 候補を返す（展開はしない）。"""
    with zipfile.ZipFile(archive_path) as zf:
        files = [info for info in zf.infolist() if not info.is_dir()]
    images = [info for info in files
              if os.path.splitext(info.filename)[1].lower() in SOURCE_EXTS]
    candidates: dict[str, int] = {}
    for info in images:
        parts = info.filename.replace("\\", "/").split("/")
        for idx, part in enumerate(parts[:-1]):
            if part.lower() in ZII_SOURCE_FOLDER_NAMES:
                folder = "/".join(parts[:idx + 1]) or part
                candidates[folder] = candidates.get(folder, 0) + 1
    return [info.filename for info in files], images, candidates


def inspect_archive_summary(report, archive_path: str) -> dict:
    """大型ZIP用の軽量目録。全ファイル名/ZipInfoの複製listを作らない。"""
    total_files = 0
    image_count = 0
    image_names = []
    candidates: dict[str, int] = {}
    ext_counts: dict[str, int] = {}
    with zipfile.ZipFile(archive_path) as zf:
        for idx, info in enumerate(zf.infolist(), start=1):
            if report.cancelled:
                break
            if info.is_dir():
                continue
            total_files += 1
            name = info.filename.replace("\\", "/")
            ext = os.path.splitext(name)[1].lower()
            if ext in SOURCE_EXTS:
                image_count += 1
                image_names.append(info.filename)
                ext_counts[ext] = ext_counts.get(ext, 0) + 1
                parts = [part for part in name.split("/") if part]
                for part_idx, part in enumerate(parts[:-1]):
                    if part.lower() in ZII_SOURCE_FOLDER_NAMES:
                        folder = "/".join(parts[:part_idx + 1]) or part
                        candidates[folder] = candidates.get(folder, 0) + 1
                        break
            if idx % 2000 == 0:
                report(f"圧縮包の目録を確認中... {idx}件")
            elif idx % 250 == 0:
                report.cooperate()
    return {
        "total_files": total_files,
        "image_count": image_count,
        "candidates": candidates,
        "ext_counts": ext_counts,
        "image_names": sorted(image_names),
    }


def extract_to_buffer(parent: QWidget, archive_path: str) -> str | None:
    """zipを一時バッファへ展開する。進捗表示とキャンセルに対応する。"""
    buffer_dir = tempfile.mkdtemp(prefix="jpeg_rename_buffer_")
    progress = QProgressDialog(parent.tr("圧縮ファイルを一時バッファに展開しています..."),
                               parent.tr("キャンセル"), 0, 0, parent)
    progress.setWindowTitle(parent.tr("解凍中"))
    progress.setWindowModality(Qt.WindowModal)
    progress.setMinimumDuration(0)
    progress.setAutoClose(False)
    progress.show()
    try:
        with zipfile.ZipFile(archive_path) as zf:
            members = [item for item in zf.infolist() if not item.is_dir()]
            progress.setMaximum(max(1, len(members)))
            for index, item in enumerate(members, 1):
                # Zip Slip対策：展開先の外へ出る名前は拒否する。
                target = os.path.abspath(os.path.join(buffer_dir, item.filename))
                if os.path.commonpath((buffer_dir, target)) != os.path.abspath(buffer_dir):
                    raise RuntimeError(f"危険なパスを含む圧縮ファイルです: {item.filename}")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(item) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                progress.setValue(index)
                progress.setLabelText(parent.tr("解凍中") + f"  {index}/{len(members)}\n{item.filename}")
                QCoreApplication.processEvents()
                if progress.wasCanceled():
                    shutil.rmtree(buffer_dir, ignore_errors=True)
                    return None
        return buffer_dir
    except Exception:
        shutil.rmtree(buffer_dir, ignore_errors=True)
        raise
    finally:
        progress.close()


def iter_source_files(source_dir: str, recursive: bool, ext: str):
    """大型フォルダを全件list化せず、対象ファイルを1件ずつ返す。"""
    ext_lower = ext.lower()
    if recursive:
        for root_dir, dirs, names in os.walk(source_dir):
            dirs.sort()
            for name in sorted(names):
                if name.lower().endswith(ext_lower):
                    yield os.path.join(root_dir, name)
    else:
        with os.scandir(source_dir) as it:
            entries = sorted((e for e in it if e.is_file()), key=lambda e: e.name.lower())
        for entry in entries:
            if entry.name.lower().endswith(ext_lower):
                yield entry.path


def convert_folder_worker(report, source_dir, recursive, source_ext, output_dir, options):
    """フォルダ画像を逐次列挙し、選択された形式で保存しながらリネームする。"""
    start = time.time()
    done = converted = skipped = failed = 0
    logs: list[str] = []

    def log(line: str) -> None:
        if len(logs) < 500:
            logs.append(line)

    for source_path in iter_source_files(source_dir, recursive, source_ext):
        if report.cancelled:
            log("ユーザー操作で停止しました")
            break
        done += 1
        new_name = build_new_name(source_path, options.get("output_format", "jpeg"))
        if new_name is None:
            skipped += 1
            log(f"スキップ（名前ルール不一致）: {source_path}")
            if done % 10 == 0:
                report(f"処理済み {done}  成功{converted} スキップ{skipped} エラー{failed}")
            else:
                report.cooperate()
            continue

        rel_parent = os.path.relpath(os.path.dirname(source_path), source_dir)
        if rel_parent == ".":
            rel_parent = ""
        out_parent = os.path.join(output_dir, rel_parent)
        os.makedirs(out_parent, exist_ok=True)
        out_path, should_skip = resolve_collision(
            os.path.join(out_parent, new_name), options["overwrite_mode"])
        if should_skip:
            skipped += 1
            log(f"スキップ（既存ファイルあり）: {out_path}")
            if done % 10 == 0:
                report(f"処理済み {done}  成功{converted} スキップ{skipped} エラー{failed}")
            else:
                report.cooperate()
            continue

        try:
            _write_output_image(source_path, out_path, options, log, source_path)
            if options["delete_source"]:
                os.remove(source_path)
            converted += 1
        except Exception as exc:
            failed += 1
            log(f"エラー: {source_path} ({exc})")

        if done % 10 == 0:
            report(f"処理済み {done}  成功{converted} スキップ{skipped} エラー{failed}")
        else:
            report.cooperate()

    return {
        "done": done, "total": done, "converted": converted, "skipped": skipped,
        "failed": failed, "elapsed": time.time() - start,
        "stopped": report.cancelled, "logs": logs,
    }


def archive_convert_worker(report, archive_path, source_prefix, source_ext, output_dir, options):
    """ZIP内画像を展開フォルダを作らず、選択形式で保存・リネームする。"""
    prefix = (source_prefix or "").replace("\\", "/").strip("/")
    prefix_slash = prefix + "/" if prefix else ""
    ext_lower = source_ext.lower()
    start = time.time()
    done = converted = skipped = failed = 0
    logs: list[str] = []

    def log(line: str) -> None:
        if len(logs) < 500:
            logs.append(line)

    with zipfile.ZipFile(archive_path) as zf:
        members = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            if prefix_slash and not name.startswith(prefix_slash):
                continue
            if not name.lower().endswith(ext_lower):
                continue
            members.append(info)
        members.sort(key=lambda item: item.filename)
        total = len(members)
        if total == 0:
            return {"done": 0, "total": 0, "converted": 0, "skipped": 0,
                    "failed": 0, "elapsed": time.time() - start, "stopped": False,
                    "logs": [f"対象ファイルがありません: {source_ext}"]}

        for info in members:
            if report.cancelled:
                log("ユーザー操作で停止しました")
                break
            done += 1
            report.cooperate()
            archive_name = info.filename.replace("\\", "/")
            new_name = build_new_name(archive_name, options.get("output_format", "jpeg"))
            if new_name is None:
                skipped += 1
                log(f"スキップ（名前ルール不一致）: {archive_name}")
                if done % 10 == 0 or done == total:
                    report(f"{done}/{total}  成功{converted} スキップ{skipped} エラー{failed}")
                continue

            rel_name = archive_name[len(prefix_slash):] if prefix_slash and archive_name.startswith(prefix_slash) else archive_name
            rel_parent = os.path.dirname(rel_name)
            out_parent = os.path.join(output_dir, rel_parent) if rel_parent else output_dir
            os.makedirs(out_parent, exist_ok=True)
            out_path, should_skip = resolve_collision(
                os.path.join(out_parent, new_name), options["overwrite_mode"])
            if should_skip:
                skipped += 1
                log(f"スキップ（既存ファイルあり）: {out_path}")
                if done % 10 == 0 or done == total:
                    report(f"{done}/{total}  成功{converted} スキップ{skipped} エラー{failed}")
                continue

            try:
                with zf.open(info, "r") as source:
                    _write_output_image(source, out_path, options, log, archive_name)
                converted += 1
            except Exception as exc:
                failed += 1
                log(f"エラー: {archive_name} ({exc})")

            if done % 5 == 0 or done == total:
                report(f"{done}/{total}  成功{converted} スキップ{skipped} エラー{failed}")

    return {"done": done, "total": done, "converted": converted,
            "skipped": skipped, "failed": failed, "elapsed": time.time() - start,
            "stopped": report.cancelled, "logs": logs}


# ---------------------------------------------------------------------------
# 解凍前プレビュー
# ---------------------------------------------------------------------------
def inspect_preview_source(report, source: str, is_archive: bool, recursive: bool) -> dict:
    """Inspect in a worker; retain only image names, never extract the archive."""
    if is_archive:
        return inspect_archive_summary(report, source)
    names = []
    ext_counts = {}
    total = 0
    for root, dirs, files in os.walk(source):
        dirs.sort()
        if not recursive:
            dirs[:] = []
        for name in sorted(files):
            if report.cancelled:
                return {"total_files": total, "image_count": len(names), "candidates": {}, "ext_counts": ext_counts, "image_names": names}
            total += 1
            ext = os.path.splitext(name)[1].lower()
            if ext in SOURCE_EXTS:
                names.append(os.path.join(root, name))
                ext_counts[ext] = ext_counts.get(ext, 0) + 1
            if total % 250 == 0:
                report.cooperate()
    return {"total_files": total, "image_count": len(names), "candidates": {}, "ext_counts": ext_counts, "image_names": names}


def render_conversion_preview(report, source: str, name: str, is_archive: bool, options: dict) -> dict:
    """Decode one image and prepare the selected output preview off the GUI thread."""
    if not lazy.ensure_pillow():
        raise RuntimeError("Pillow is required for image preview")
    if is_archive:
        with zipfile.ZipFile(source) as archive:
            data = archive.read(name)
    else:
        with open(name, "rb") as image_file:
            data = image_file.read()
    Image = lazy.Image

    def to_qimage(image):
        image = image.convert("RGB")
        image.thumbnail((1200, 900))
        raw = image.tobytes("raw", "RGB")
        return QImage(raw, image.width, image.height, image.width * 3, QImage.Format_RGB888).copy()

    with Image.open(io.BytesIO(data)) as image:
        size = image.size
        original = to_qimage(image.copy())
        if report.cancelled:
            return None
        if options.get("output_format", "jpeg") == "original":
            return {"original": original, "output": original.copy(), "size": size,
                    "source_bytes": len(data), "output_bytes": len(data)}

        exif_bytes = None
        if options.get("preserve_exif", True):
            try:
                exif = image.getexif()
                if exif:
                    exif[0xA002], exif[0xA003] = image.width, image.height
                    exif_bytes = exif.tobytes()
            except Exception:
                pass
        if image.mode not in ("RGB", "L"):
            if "A" in image.mode:
                background = Image.new("RGB", image.size, (255, 255, 255))
                background.paste(image, mask=image.getchannel("A"))
                image = background
            else:
                image = image.convert("RGB")
        output = io.BytesIO()
        kwargs = {"format": "JPEG", "quality": options["quality"], "optimize": options["optimize"],
                  "progressive": options["progressive"], "subsampling": options["subsampling"], "dct_method": "int"}
        if exif_bytes is not None:
            kwargs["exif"] = exif_bytes
        try:
            image.save(output, **kwargs)
        except TypeError:
            kwargs.pop("dct_method", None)
            image.save(output, **kwargs)
        output_data = output.getvalue()
    with Image.open(io.BytesIO(output_data)) as converted_image:
        converted = to_qimage(converted_image)
    return {"original": original, "output": converted, "size": size,
            "source_bytes": len(data), "output_bytes": len(output_data)}


def render_composite_preview(report, source: str, image_names: list[str], is_archive: bool) -> dict:
    """Render bounded-size previews; the PNG conversion itself keeps full source pixels."""
    if not lazy.ensure_pillow():
        raise RuntimeError("Pillowがインストールされていません。")
    source_dimensions = []
    source_bytes = 0
    for name in image_names:
        if report.cancelled:
            return None
        data = _read_image_bytes(source, name, is_archive)
        source_bytes += len(data)
        source_dimensions.append(_oriented_image_size(data))

    cell_width = max(width for width, _height in source_dimensions)
    cell_height = max(height for _width, height in source_dimensions)
    full_width, full_height = cell_width * 2, cell_height * 2
    scale = min(1.0, 1400 / full_width, 1000 / full_height)
    preview_cell_width = max(1, round(cell_width * scale))
    preview_cell_height = max(1, round(cell_height * scale))
    output_preview = lazy.Image.new("RGB", (preview_cell_width * 2, preview_cell_height * 2), "white")

    tile_width, tile_height, gutter = 560, 360, 12
    sheet = lazy.Image.new("RGB", (tile_width * 2 + gutter * 3,
                                    tile_height * 2 + gutter * 3), "#e8edf2")
    resampling = getattr(lazy.Image, "Resampling", lazy.Image).LANCZOS
    for index, name in enumerate(image_names):
        if report.cancelled:
            return None
        image = _decode_composite_source(_read_image_bytes(source, name, is_archive))
        thumb = image.copy()
        thumb.thumbnail((tile_width, tile_height), resampling)
        left = gutter + (index % 2) * (tile_width + gutter) + (tile_width - thumb.width) // 2
        top = gutter + (index // 2) * (tile_height + gutter) + (tile_height - thumb.height) // 2
        sheet.paste(thumb, (left, top))
        scaled_width = max(1, round(image.width * scale))
        scaled_height = max(1, round(image.height * scale))
        scaled = image.resize((scaled_width, scaled_height), resampling)
        output_x = (index % 2) * preview_cell_width + (preview_cell_width - scaled_width) // 2
        output_y = (index // 2) * preview_cell_height + (preview_cell_height - scaled_height) // 2
        output_preview.paste(scaled, (output_x, output_y))
        image.close()
        thumb.close()
        scaled.close()

    def to_qimage(image, max_size=(1400, 1000)):
        preview = image.copy()
        preview.thumbnail(max_size)
        preview = preview.convert("RGB")
        raw = preview.tobytes("raw", "RGB")
        return QImage(raw, preview.width, preview.height, preview.width * 3,
                      QImage.Format_RGB888).copy()

    return {"original": to_qimage(sheet), "output": to_qimage(output_preview),
            "size": (full_width, full_height), "source_dimensions": source_dimensions,
            "source_bytes": source_bytes}


# ---------------------------------------------------------------------------
# 候補フォルダ選択ダイアログ
# ---------------------------------------------------------------------------
class FolderChoiceDialog(QDialog):
    def __init__(self, candidates: list[str], found_name: str, parent: QWidget | None = None):
        super().__init__(parent)
        from core.i18n import tr

        self.setWindowTitle(tr("入力フォルダを選択"))
        screen = self.screen()
        available = screen.availableGeometry() if screen is not None else None
        width = min(920, int(available.width() * .92)) if available else 920
        height = min(520, int(available.height() * .85)) if available else 520
        self.resize(max(1, width), max(1, height))
        self._candidates = candidates

        layout = QVBoxLayout(self)
        layout.addWidget(hint_label(
            f"「{found_name}」" + tr("という名前のフォルダが複数見つかりました。使用するフォルダを選択してください。")
        ))

        body = QHBoxLayout()
        self.list = QListWidget()
        self.list.addItems(candidates)
        self.list.setCurrentRow(0)
        self.list.itemDoubleClicked.connect(lambda _i: self.accept())
        self.list.currentRowChanged.connect(self._update_preview)
        body.addWidget(self.list, 1)

        preview_side = QVBoxLayout()
        self.preview_info = hint_label("")
        preview_side.addWidget(self.preview_info)
        self.preview_image = QLabel()
        self.preview_image.setAlignment(Qt.AlignCenter)
        self.preview_image.setMinimumSize(240, 240)
        self.preview_image.setStyleSheet("background: #202020; border: 1px solid #666;")
        preview_side.addWidget(self.preview_image, 1)
        body.addLayout(preview_side, 1)
        layout.addLayout(body, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText(tr("選択"))
        buttons.button(QDialogButtonBox.Cancel).setText(tr("キャンセル"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._update_preview(0)

    def selected(self) -> str:
        row = self.list.currentRow()
        return self._candidates[row] if 0 <= row < len(self._candidates) else ""

    def _update_preview(self, row: int) -> None:
        folder = self._candidates[row] if 0 <= row < len(self._candidates) else ""
        sample, count = preview_image_in_folder(folder) if folder else ("", 0)
        if not sample:
            self.preview_info.setText(self.tr("このフォルダ内にプレビューできる画像はありません。"))
            self.preview_image.setPixmap(QPixmap())
            self.preview_image.setText(self.tr("画像なし"))
            return

        pixmap = pixmap_from_image(sample)
        self.preview_info.setText(
            f"{self.tr('画像数')}: {count}\n{self.tr('プレビュー')}: {os.path.basename(sample)}")
        if pixmap is None:
            self.preview_image.setPixmap(QPixmap())
            self.preview_image.setText(self.tr("プレビューを読み込めませんでした"))
            return
        self.preview_image.setText("")
        self.preview_image.setPixmap(pixmap)


# ---------------------------------------------------------------------------
# 画面
# ---------------------------------------------------------------------------
class JpegRenameTool(ToolTab):
    TITLE = "画像変換・リネーム"
    DESCRIPTION = "画像形式の変換・リネームに加え、同一撮影番号の画像1〜4を原寸のまま2×2合成できます。"
    SETTINGS_FILE = "jpeg_rename_settings.json"

    def build(self):
        self.store = JsonStore(self.SETTINGS_FILE)
        self._task = None
        self._catalog_task = None
        self._catalog_tasks = set()
        self._preview_tasks = set()
        self._preview_generation = 0
        self._source_generation = 0
        self._catalog_source = ""
        self._catalog_is_archive = False
        self._archive_summary = None
        self._preview_names = []
        self._preview_groups = []
        self._group_records = []
        self._multi_file_paths = []
        self._multi_file_source = ""
        self._preview_index = 0
        self._restoring = True
        self._source_timer = QTimer(self)
        self._source_timer.setSingleShot(True)
        self._source_timer.setInterval(250)
        self._source_timer.timeout.connect(self.preview_source)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(150)
        self._preview_timer.timeout.connect(self._render_current)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        self.description = hint_label(self.tr(self.DESCRIPTION))
        layout.addWidget(self.description)
        sections = QSplitter(Qt.Vertical)
        self.sections = sections
        settings = QWidget()
        top = QVBoxLayout(settings)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        top.addWidget(self._build_folder_box())
        top.addWidget(self._build_output_box())
        sections.addWidget(settings)
        sections.addWidget(self._build_preview_box())
        sections.setStretchFactor(0, 0)
        sections.setStretchFactor(1, 1)
        sections.setSizes([250, 500])
        layout.addWidget(sections, 1)
        layout.addLayout(self._build_action_row())
        self._restore_settings()
        self._restoring = False
        self.source_path.changed.connect(self._on_source_changed)
        self.ext_combo.currentTextChanged.connect(self._rebuild_preview_index)
        self.candidate_combo.currentIndexChanged.connect(self._rebuild_preview_index)
        self.recursive.toggled.connect(self._on_recursive_changed)
        self.output_format_combo.currentIndexChanged.connect(self._on_output_format_changed)
        self._update_output_format_ui()
        for signal in (self.quality_spin.valueChanged, self.sub_combo.currentTextChanged,
                       self.optimize.toggled, self.progressive.toggled, self.preserve_exif.toggled):
            signal.connect(self._schedule_render)
        QTimer.singleShot(0, self._initialize_preview)

    def prepare_file_shell(self):
        pass

    def file_settings_widget(self):
        return None

    def _build_folder_box(self):
        box = SectionBox("フォルダ設定")
        self.bind(box.setTitle, "フォルダ設定")
        self._shell_path_section = box
        self.source_path = PathRow("入力元（フォルダ / ZIP）", mode="folder", label_width=155)
        self.source_path.button.setText(self.tr("参照") + " ▾")
        self.source_path.button.clicked.disconnect()
        self.source_path.button.clicked.connect(self._choose_input_source)
        box.add(self.source_path)
        self.output_path = PathRow("出力フォルダ", mode="folder", label_width=155)
        box.add(self.output_path)
        row = FlowLayout()
        self.candidate_combo = QComboBox()
        self.candidate_combo.addItem(self.tr("入力フォルダ全体"), "")
        self.candidate_combo.setMinimumContentsLength(12)
        self.candidate_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        constrain_combo(self.candidate_combo, 18)
        row.add_field(QLabel(self.tr("処理対象フォルダ")), self.candidate_combo)
        self.ext_combo = QComboBox()
        self.ext_combo.setEditable(True)
        self.ext_combo.addItems(SOURCE_EXTS)
        self.ext_combo.setMaximumWidth(110)
        row.add_field(QLabel(self.tr("対象画像の拡張子")), self.ext_combo)
        self.recursive = QCheckBox(self.tr("サブフォルダも検索"))
        self.recursive.setChecked(True)
        row.addWidget(self.recursive)
        box.add(row)
        self.source_summary = hint_label(self.tr("入力元を選択するとプレビューを自動で読み込みます。"))
        box.add(self.source_summary)
        return box

    def _build_output_box(self):
        box = SectionBox("出力設定")
        self.bind(box.setTitle, "出力設定")
        grid = QGridLayout()
        grid.addWidget(QLabel(self.tr("出力形式")), 0, 0)
        self.output_format_combo = QComboBox()
        self.output_format_combo.addItem(self.tr("JPEGに変換"), "jpeg")
        self.output_format_combo.addItem(self.tr("元画像の形式を維持（リネームのみ）"), "original")
        self.output_format_combo.addItem(self.tr("同一撮影番号の画像1〜4を2×2合成（PNG）"), "composite_png")
        grid.addWidget(self.output_format_combo, 0, 1, 1, 4)

        self.quality_label = QLabel(self.tr("品質"))
        grid.addWidget(self.quality_label, 1, 0)
        self.quality_slider = QSlider(Qt.Horizontal)
        self.quality_slider.setRange(1, 100)
        self.quality_slider.setValue(92)
        grid.addWidget(self.quality_slider, 1, 1)
        self.quality_spin = QSpinBox()
        self.quality_spin.setRange(1, 100)
        self.quality_spin.setValue(92)
        self.quality_slider.valueChanged.connect(self.quality_spin.setValue)
        self.quality_spin.valueChanged.connect(self.quality_slider.setValue)
        grid.addWidget(self.quality_spin, 1, 2)
        self.subsampling_label = QLabel(self.tr("サブサンプリング"))
        grid.addWidget(self.subsampling_label, 1, 3)
        self.sub_combo = QComboBox()
        self.sub_combo.addItems(["4:4:4", "4:2:2", "4:2:0"])
        self.sub_combo.setCurrentText("4:2:0")
        grid.addWidget(self.sub_combo, 1, 4)

        grid.addWidget(QLabel(self.tr("同名ファイル")), 2, 0)
        self.mode_combo = QComboBox()
        self.tr_.bind_items(lambda items: _fill_combo(self.mode_combo, items),
                            ["連番を付けて別名保存", "上書きする", "スキップする"])
        grid.addWidget(self.mode_combo, 2, 1, 1, 2)
        flags = FlowLayout()
        self.optimize = QCheckBox(self.tr("最適化する"))
        self.optimize.setChecked(True)
        self.progressive = QCheckBox(self.tr("プログレッシブJPEG"))
        self.preserve_exif = QCheckBox(self.tr("EXIFを保持する"))
        self.preserve_exif.setChecked(True)
        self.delete_source = QCheckBox(self.tr("処理後に元ファイルを削除する"))
        for widget in (self.optimize, self.progressive, self.preserve_exif, self.delete_source):
            flags.addWidget(widget)
        grid.addLayout(flags, 3, 0, 1, 5)
        grid.setColumnStretch(1, 1)
        box.add(grid)
        self._jpeg_controls = [self.quality_label, self.quality_slider, self.quality_spin,
                               self.subsampling_label, self.sub_combo, self.optimize,
                               self.progressive, self.preserve_exif]
        self._output_settings_box = box
        return box

    def _selected_output_format(self):
        return str(self.output_format_combo.currentData() or "jpeg")

    def _on_output_format_changed(self, *_):
        self._update_output_format_ui()
        self._rebuild_preview_index()

    def _update_output_format_ui(self):
        jpeg_enabled = self._selected_output_format() == "jpeg"
        for widget in self._jpeg_controls:
            widget.setEnabled(jpeg_enabled)


    def _build_preview_box(self):
        from core.imageloader import ImageTile
        self.preview_tabs = QTabWidget()
        self.preview_tabs.setMinimumHeight(260)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(6, 6, 6, 6)
        navigation = QHBoxLayout()
        self.prev_btn = QPushButton(self.tr("◀ 前へ"))
        self.prev_btn.clicked.connect(lambda: self._move(-1))
        self.next_btn = QPushButton(self.tr("次へ ▶"))
        self.next_btn.clicked.connect(lambda: self._move(1))
        self.position_label = QLabel("0 / 0")
        navigation.addWidget(self.prev_btn)
        navigation.addWidget(self.position_label)
        navigation.addWidget(self.next_btn)
        self.preview_info = hint_label("")
        navigation.addWidget(self.preview_info, 1)
        layout.addLayout(navigation)
        images = QHBoxLayout()
        for attr, title, caption_attr in (("original_image", "原画像", "original_caption"),
                                          ("output_image", "出力プレビュー", "output_caption")):
            column = QVBoxLayout()
            caption = QLabel(self.tr(title))
            setattr(self, caption_attr, caption)
            column.addWidget(caption)
            image = ImageTile(self.tr("入力元を選択してください。"))
            image.setMinimumSize(160, 160)
            image.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
            image.set_background("#202b38")
            image.setStyleSheet("QLabel { background:#202b38; color:#dde6f0; border:1px solid #9baec2; }")
            setattr(self, attr, image)
            column.addWidget(image, 1)
            images.addLayout(column, 1)
        self.jpeg_image = self.output_image  # Backward-compatible alias for existing UI integrations.
        layout.addLayout(images, 1)
        self.preview_page = page
        self.preview_tabs.addTab(page, self.tr("プレビュー"))
        self.log = LogPanel()
        self.preview_tabs.addTab(self.log, self.tr("ログ"))
        self.prev_btn.setEnabled(False)
        self.next_btn.setEnabled(False)
        return self.preview_tabs

    def _build_action_row(self):
        row = QHBoxLayout()
        self.btn_start = QPushButton(self.tr("処理開始"))
        self.btn_start.clicked.connect(self.start_convert)
        self.btn_stop = QPushButton(self.tr("停止"))
        self.btn_stop.clicked.connect(self.stop_convert)
        self.btn_stop.setEnabled(False)
        row.addWidget(self.btn_start)
        row.addWidget(self.btn_stop)
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(320)
        row.addWidget(self.progress, 1)
        self.progress_label = QLabel("0 / 0")
        row.addWidget(self.progress_label)
        self.status_label = QLabel(self.tr("待機中"))
        row.addWidget(self.status_label)
        return row

    def _initialize_preview(self):
        if self._closing:
            return
        self.sections.setCollapsible(1, False)
        self._on_source_changed()

    def _show_preview(self):
        self.preview_tabs.setCurrentWidget(self.preview_page)

    def _show_log(self):
        self.preview_tabs.setCurrentWidget(self.log)

    def _placeholder(self, text):
        for image in (self.original_image, self.output_image):
            image.set_placeholder(text)
            image.clear_image()

    def _on_source_changed(self, *_):
        if self._restoring or self._closing:
            return
        if self.source_path.value() != self._multi_file_source:
            self._multi_file_paths = []
            self._multi_file_source = ""
        self._source_generation += 1
        self._preview_generation += 1
        for task in self._catalog_tasks | self._preview_tasks:
            task.cancel()
        self._catalog_task = None
        self._catalog_source = ""
        self._archive_summary = None
        self._preview_names = []
        self._preview_groups = []
        self._group_records = []
        self._preview_index = 0
        self._preview_timer.stop()
        self._show_preview()
        self._placeholder(self.tr("読み込み中..."))
        self.position_label.setText("0 / 0")
        self.preview_info.setText("")
        self.prev_btn.setEnabled(False)
        self.next_btn.setEnabled(False)
        self.source_summary.setText(self.tr("入力元を確認しています..."))
        self._source_timer.start()

    def _on_recursive_changed(self, *_):
        if not self._catalog_is_archive:
            self._on_source_changed()

    def _choose_input_source(self):
        menu = QMenu(self)
        folder_action = menu.addAction(self.tr("フォルダを選択"))
        image_action = menu.addAction(self.tr("画像ファイルを複数選択"))
        archive_action = menu.addAction("ZIP / ZIT / ZIQ / ZII")
        chosen = menu.exec(self.source_path.button.mapToGlobal(self.source_path.button.rect().bottomLeft()))
        if chosen == archive_action:
            self.choose_archive()
        elif chosen == image_action:
            self.choose_image_files()
        elif chosen == folder_action:
            self._multi_file_paths = []
            self._multi_file_source = ""
            path = QFileDialog.getExistingDirectory(self, self.tr("入力フォルダを選択"), self.source_path.value())
            if path:
                self.source_path.set_value(path)

    def choose_image_files(self):
        if self._task is not None:
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, self.tr("変換する画像を複数選択"), self.source_path.value(),
            "Images (" + " ".join("*" + ext for ext in SOURCE_EXTS) + ");;All files (*)")
        if not paths:
            return
        common_dir = os.path.commonpath([os.path.dirname(path) for path in paths])
        if not os.path.isdir(common_dir):
            common_dir = os.path.dirname(common_dir)
        self._multi_file_paths = sorted(set(os.path.abspath(path) for path in paths), key=str.casefold)
        self._multi_file_source = common_dir
        self.source_path.set_value(common_dir)
        # set_value emits changed synchronously; replace the pending folder scan with
        # the exact multi-selection so preview and conversion operate on the same set.
        self._source_timer.stop()
        self.preview_source()

    def choose_archive(self):
        if self._task is not None:
            return
        path, _ = QFileDialog.getOpenFileName(self, self.tr("圧縮ファイルを選択"),
            self.store.get("last_archive_dir", ""), "ZIP / ZIT / ZIQ / ZII (*.zip *.zit *.ziq *.zii);;All files (*)")
        if path:
            self._multi_file_paths = []
            self._multi_file_source = ""
            self.source_path.set_value(path)

    def preview_source(self):
        """Automatic nonmodal inspection for both archive and directory inputs."""
        if self._closing or self._task is not None:
            return
        self._source_timer.stop()
        source = self.source_path.value()
        if self._multi_file_paths:
            selected = [path for path in self._multi_file_paths if os.path.isfile(path)]
            self._multi_file_paths = selected
            if not selected:
                self._multi_file_paths = []
            else:
                self._catalog_source = source
                self._catalog_is_archive = False
                self._archive_summary = {
                    "total_files": len(selected), "image_count": len(selected),
                    "candidates": {}, "ext_counts": {}, "image_names": selected,
                }
                self.candidate_combo.blockSignals(True)
                self.candidate_combo.clear()
                self.candidate_combo.addItem(self.tr("選択した画像"), "")
                self.candidate_combo.setEnabled(False)
                self.candidate_combo.blockSignals(False)
                self.recursive.setEnabled(False)
                self.delete_source.setEnabled(True)
                ext_counts = {}
                for path in selected:
                    ext = os.path.splitext(path)[1].lower()
                    ext_counts[ext] = ext_counts.get(ext, 0) + 1
                if ext_counts and (normalize_ext(self.ext_combo.currentText()) or "").lower() not in ext_counts:
                    self.ext_combo.blockSignals(True)
                    self.ext_combo.setCurrentText(max(ext_counts, key=ext_counts.get))
                    self.ext_combo.blockSignals(False)
                self.source_summary.setText(f"{self.tr('選択ファイル数')}: {len(selected)}")
                self._rebuild_preview_index()
                self._show_preview()
                return
        if not source or not os.path.exists(source):
            self.source_summary.setText(self.tr("有効な入力元を指定してください。"))
            self._placeholder(self.tr("入力元を選択してください。"))
            return
        if source == self._catalog_source and self._archive_summary is not None:
            self._show_preview()
            return
        is_archive = os.path.isfile(source)
        generation = self._source_generation
        task = BackgroundTask(inspect_preview_source, source, is_archive,
                              self.recursive.isChecked(), parent=self, workload="interactive")
        self._catalog_task = task
        self._catalog_tasks.add(task)
        task.finished_ok.connect(lambda result, t=task: self._catalog_ready(t, generation, source, is_archive, result))
        task.failed.connect(lambda message, detail, t=task: self._catalog_failed(t, generation, message))
        task.start()

    def _catalog_ready(self, task, generation, source, is_archive, summary):
        self._catalog_tasks.discard(task)
        task.deleteLater()
        if self._closing or generation != self._source_generation or task is not self._catalog_task:
            return
        self._catalog_task = None
        self._catalog_source = source
        self._catalog_is_archive = is_archive
        self._archive_summary = summary
        self.candidate_combo.blockSignals(True)
        self.candidate_combo.clear()
        candidates = summary.get("candidates", {})
        for folder, count in sorted(candidates.items()):
            self.candidate_combo.addItem(f"{folder} ({count})", folder)
        self.candidate_combo.addItem(self.tr("圧縮包全体") if is_archive else self.tr("入力フォルダ全体"), "")
        self.candidate_combo.setEnabled(is_archive and bool(candidates))
        self.candidate_combo.blockSignals(False)
        self.recursive.setEnabled(not is_archive)
        self.delete_source.setEnabled(not is_archive)
        prefix = str(self.candidate_combo.currentData() or "").strip("/")
        ext_counts = {}
        for name in summary["image_names"]:
            if not prefix or name.replace("\\", "/").startswith(prefix + "/"):
                ext = os.path.splitext(name)[1].lower()
                ext_counts[ext] = ext_counts.get(ext, 0) + 1
        if ext_counts and (normalize_ext(self.ext_combo.currentText()) or "").lower() not in ext_counts:
            self.ext_combo.blockSignals(True)
            self.ext_combo.setCurrentText(max(ext_counts, key=ext_counts.get))
            self.ext_combo.blockSignals(False)
        self.source_summary.setText(f"{self.tr('ファイル数')}: {summary['total_files']}   {self.tr('画像数')}: {summary['image_count']}")
        if is_archive and not self.output_path.value():
            self.output_path.set_value(os.path.join(os.path.dirname(source), os.path.splitext(os.path.basename(source))[0] + "_Image_Output"))
        if is_archive:
            self.store.set("last_archive_dir", os.path.dirname(source))
        self._rebuild_preview_index()
        self._show_preview()

    def _catalog_failed(self, task, generation, message):
        self._catalog_tasks.discard(task)
        task.deleteLater()
        if self._closing or generation != self._source_generation or task is not self._catalog_task:
            return
        self._catalog_task = None
        self._archive_summary = None
        self.source_summary.setText(self.tr("読み込みエラー") + ": " + message)
        self._placeholder(self.tr("プレビューを読み込めませんでした"))

    def _rebuild_preview_index(self, *_):
        if self._restoring or not self._archive_summary:
            return
        image_names = self._filtered_image_names()
        if self._selected_output_format() == "composite_png":
            self._group_records = self._attach_group_relative_dirs(group_capture_images(image_names))
            self._preview_groups = [group for group in self._group_records if group["complete"]]
            self._preview_names = [group["views"][1] for group in self._preview_groups]
        else:
            self._group_records = []
            self._preview_groups = []
            self._preview_names = image_names
        self._preview_index = 0
        self._schedule_render()

    def _filtered_image_names(self):
        ext = (normalize_ext(self.ext_combo.currentText()) or "").lower()
        prefix = str(self.candidate_combo.currentData() or "").replace("\\", "/").strip("/")
        return [name for name in self._archive_summary["image_names"]
            if (self._multi_file_paths or (ext and name.lower().endswith(ext)))
            and (not prefix or name.replace("\\", "/").startswith(prefix + "/"))]

    def _attach_group_relative_dirs(self, groups):
        source_root = self._catalog_source
        if self._multi_file_paths:
            source_root = os.path.commonpath([os.path.dirname(path) for path in self._multi_file_paths])
            if not os.path.isdir(source_root):
                source_root = os.path.dirname(source_root)
        prefix = str(self.candidate_combo.currentData() or "").replace("\\", "/").strip("/")
        for group in groups:
            sample = group["views"].get(1) or next(iter(group["views"].values()), "")
            if self._catalog_is_archive:
                normalized = sample.replace("\\", "/")
                if prefix and normalized.startswith(prefix + "/"):
                    normalized = normalized[len(prefix) + 1:]
                group["relative_dir"] = os.path.dirname(normalized).replace("/", os.sep)
            else:
                relative = os.path.relpath(os.path.dirname(sample), source_root)
                group["relative_dir"] = "" if relative == "." else relative
        return groups

    def _move(self, delta):
        if self._preview_names:
            self._preview_index = (self._preview_index + delta) % len(self._preview_names)
            self._schedule_render()

    def _schedule_render(self, *_):
        if self._restoring or self._closing:
            return
        self._preview_generation += 1
        for task in self._preview_tasks:
            task.cancel()
        self._placeholder(self.tr("プレビューを準備中..."))
        self._preview_timer.start()

    def _conversion_options(self):
        return {"output_format": self._selected_output_format(),
                "quality": self.quality_spin.value(), "optimize": self.optimize.isChecked(),
                "progressive": self.progressive.isChecked(), "preserve_exif": self.preserve_exif.isChecked(),
                "delete_source": self.delete_source.isChecked() and not self._catalog_is_archive,
                "overwrite_mode": self._overwrite_mode(), "subsampling": subsampling_value(self.sub_combo.currentText())}

    def _render_current(self):
        if self._closing:
            return
        composite_mode = self._selected_output_format() == "composite_png"
        if composite_mode:
            self.original_caption.setText(self.tr("合成対象（左上から画像1〜4）"))
            self.output_caption.setText(self.tr("合成後（PNG・原寸）"))
        else:
            self.original_caption.setText(self.tr("原画像"))
            self.output_caption.setText(self.tr("出力プレビュー"))
        total = len(self._preview_names)
        self.position_label.setText(f"{self._preview_index + 1 if total else 0} / {total}")
        self.prev_btn.setEnabled(total > 1)
        self.next_btn.setEnabled(total > 1)
        if not total:
            self._placeholder(self.tr("対象画像なし"))
            if composite_mode:
                incomplete = len(self._group_records)
                message = self.tr("4枚セットが見つかりません。撮影番号と画像番号1〜4を確認してください。")
                if incomplete:
                    message += f" ({self.tr('不完全な組')} {incomplete})"
                self.preview_info.setText(message)
            else:
                self.preview_info.setText(self.tr("選択したフォルダ・拡張子に一致する画像がありません。"))
            return
        name = self._preview_names[self._preview_index]
        generation = self._preview_generation
        if composite_mode:
            group = self._preview_groups[self._preview_index]
            image_names = [group["views"][view] for view in (1, 2, 3, 4)]
            task = BackgroundTask(render_composite_preview, self._catalog_source, image_names,
                                 self._catalog_is_archive, parent=self, workload="interactive")
        else:
            task = BackgroundTask(render_conversion_preview, self._catalog_source, name,
                                  self._catalog_is_archive, self._conversion_options(), parent=self, workload="interactive")
        self._preview_tasks.add(task)
        task.finished_ok.connect(lambda result, t=task: self._preview_ready(t, generation, name, result))
        task.failed.connect(lambda message, detail, t=task: self._preview_failed(t, generation, name, message))
        task.start()

    def _preview_ready(self, task, generation, name, result):
        self._preview_tasks.discard(task)
        task.deleteLater()
        if self._closing or generation != self._preview_generation:
            return
        self.original_image.set_pixmap(QPixmap.fromImage(result["original"]))
        self.output_image.set_pixmap(QPixmap.fromImage(result["output"]))
        self.mark_file_workspace_ready()
        output_format = self._selected_output_format()
        if output_format == "composite_png":
            group = self._preview_groups[self._preview_index]
            width, height = result["size"]
            source_kb = result["source_bytes"] / 1024
            dimensions = " / ".join(f"{w}×{h}" for w, h in result["source_dimensions"])
            incomplete = sum(not item["complete"] for item in self._group_records)
            self.original_caption.setText(self.tr("合成対象（左上から画像1〜4）"))
            self.output_caption.setText(self.tr("合成後（PNG・原寸）"))
            self.preview_info.setText(
                f"{composite_output_name(group)}  |  {width}×{height} px\n"
                f"{self.tr('元画像')} {dimensions}  |  {source_kb:.1f} KB  |  "
                f"{self.tr('不完全な組')} {incomplete}")
            return
        self.original_caption.setText(self.tr("原画像"))
        self.output_caption.setText(self.tr("出力プレビュー"))
        new_name = build_new_name(name, output_format) or self.tr("命名規則不一致 → スキップ")
        width, height = result["size"]
        source_kb = result["source_bytes"] / 1024
        output_kb = result["output_bytes"] / 1024
        if output_format == "original":
            detail = f"{width}×{height}   {source_kb:.1f} KB   {self.tr('再圧縮なし')}"
        else:
            detail = f"{width}×{height}   {source_kb:.1f} KB → {output_kb:.1f} KB"
        self.preview_info.setText(f"{os.path.basename(name)} → {new_name}\n{detail}")

    def _preview_failed(self, task, generation, name, message):
        self._preview_tasks.discard(task)
        task.deleteLater()
        if self._closing or generation != self._preview_generation:
            return
        self._placeholder(self.tr("プレビュー読込エラー") + "\n" + message)
        self.preview_info.setText(os.path.basename(name))

    def _overwrite_mode(self):
        return {0: "auto_rename", 1: "overwrite", 2: "skip"}.get(self.mode_combo.currentIndex(), "auto_rename")

    def _set_converting(self, active):
        self.btn_start.setEnabled(not active)
        self.btn_stop.setEnabled(active)
        for widget in (self._shell_path_section, self._output_settings_box):
            widget.setEnabled(not active)
        if not active:
            self.recursive.setEnabled(not self._catalog_is_archive and not self._multi_file_paths)
            self.delete_source.setEnabled(not self._catalog_is_archive)
            self.candidate_combo.setEnabled(self._catalog_is_archive and bool((self._archive_summary or {}).get("candidates")))
            self._update_output_format_ui()

    def start_convert(self):
        if self._task is not None:
            return
        if self._catalog_task is not None or self._source_timer.isActive():
            self.status_label.setText(self.tr("入力元の読み込み完了をお待ちください。"))
            return
        source = self.source_path.value()
        if source != self._catalog_source or not self._archive_summary:
            self.preview_source()
            return
        source_ext = normalize_ext(self.ext_combo.currentText())
        if not source_ext:
            warn(self, "入力エラー", self.tr("対象画像の拡張子を指定してください。"))
            return
        output = self.output_path.value() or (source if not self._catalog_is_archive else "")
        if not output:
            warn(self, "入力エラー", self.tr("出力先を指定してください。"))
            return
        options = self._conversion_options()
        if options["output_format"] == "composite_png" and not any(
                group["complete"] for group in self._group_records):
            warn(self, "入力エラー", self.tr("同一撮影番号の画像1〜4が揃った組がありません。ファイル名と対象拡張子を確認してください。"))
            return
        if options["delete_source"]:
            from core.widgets import ask_yes_no
            if not ask_yes_no(self, "確認", self.tr("元ファイルを削除します。続けますか？")):
                return
        try:
            os.makedirs(output, exist_ok=True)
        except OSError as exc:
            error(self, "出力エラー", str(exc))
            return
        self.output_path.set_value(output)
        self.log.clear()
        self.log.append_line(f"{self.tr('開始')}: {source}")
        # Keep images visible during conversion; log is available in its own tab.
        self._set_converting(True)
        self.progress.setRange(0, 0)
        self.status_label.setText(self.tr("処理中..."))
        if options["output_format"] == "composite_png":
            self._task = BackgroundTask(composite_worker, source, self._catalog_is_archive,
                list(self._group_records), output, options, parent=self, workload="heavy_io")
        elif self._multi_file_paths:
            files = list(self._multi_file_paths)
            source_dir = os.path.commonpath([os.path.dirname(path) for path in files])
            if not os.path.isdir(source_dir):
                source_dir = os.path.dirname(source_dir)
            self._task = BackgroundTask(convert_worker, files, source_dir, output, options,
                parent=self, workload="heavy_io")
        elif self._catalog_is_archive:
            self._task = BackgroundTask(archive_convert_worker, source,
                str(self.candidate_combo.currentData() or ""), source_ext, output, options,
                parent=self, workload="heavy_io")
        else:
            self._task = BackgroundTask(convert_folder_worker, source, self.recursive.isChecked(),
                source_ext, output, options, parent=self, workload="heavy_io")
        self._task.progress.connect(self._on_progress)
        self._task.finished_ok.connect(self._on_done)
        self._task.failed.connect(self._on_failed)
        self._task.start()

    def stop_convert(self):
        if self._task is not None:
            self._task.cancel()
            self.status_label.setText(self.tr("停止中..."))

    def _on_progress(self, text):
        if self._closing:
            return
        self.progress_label.setText(text)
        self.set_status(text)
        head = text.split()[0] if text else ""
        if "/" in head:
            try:
                done, total = head.split("/")
                self.progress.setRange(0, int(total))
                self.progress.setValue(int(done))
            except ValueError:
                pass

    def _on_done(self, result):
        self._task = None
        if self._closing:
            return
        self._set_converting(False)
        self.progress.setRange(0, max(1, result["total"]))
        self.progress.setValue(result["done"])
        for line in result["logs"][:300]:
            self.log.append_line(line)
        summary = f"{self.tr('完了')}: {result['done']}/{result['total']}   {self.tr('成功')}={result['converted']}   {self.tr('スキップ')}={result['skipped']}   {self.tr('エラー')}={result['failed']}"
        self.log.append_line(summary)
        self.progress_label.setText(f"{result['done']} / {result['total']}")
        self.status_label.setText(self.tr("停止") if result["stopped"] else self.tr("完了"))
        self.set_status(summary)

    def _on_failed(self, message, detail):
        self._task = None
        if self._closing:
            return
        self._set_converting(False)
        self.progress.setRange(0, 1)
        self.log.append_line(message + "\n" + detail)
        self.status_label.setText(self.tr("処理エラー") + ": " + message)
        self._show_log()

    def _restore_settings(self):
        self.source_path.set_value(self.store.get("source_dir", ""))
        self.output_path.set_value(self.store.get("output_dir", ""))
        self.ext_combo.setCurrentText(self.store.get("ext", ".bmp"))
        self.recursive.setChecked(bool(self.store.get("recursive", True)))
        self.quality_spin.setValue(int(self.store.get("quality", 92)))
        self.sub_combo.setCurrentText(self.store.get("subsampling", "4:2:0"))
        self.optimize.setChecked(bool(self.store.get("optimize", True)))
        self.progressive.setChecked(bool(self.store.get("progressive", False)))
        self.preserve_exif.setChecked(bool(self.store.get("preserve_exif", True)))
        self.mode_combo.setCurrentIndex({"auto_rename": 0, "overwrite": 1, "skip": 2}.get(self.store.get("overwrite_mode"), 0))
        output_format = self.store.get("output_format", "jpeg")
        self.output_format_combo.setCurrentIndex(max(0, self.output_format_combo.findData(output_format)))

    def on_close(self):
        self.store.update({"source_dir": self.source_path.value(), "output_dir": self.output_path.value(),
            "ext": self.ext_combo.currentText(), "recursive": self.recursive.isChecked(),
            "quality": self.quality_spin.value(), "subsampling": self.sub_combo.currentText(),
            "optimize": self.optimize.isChecked(), "progressive": self.progressive.isChecked(),
            "preserve_exif": self.preserve_exif.isChecked(), "overwrite_mode": self._overwrite_mode(),
            "output_format": self._selected_output_format()})
        self.store.save()
        self.on_dispose()
        return True

    def on_dispose(self):
        self._closing = True
        self._source_timer.stop()
        self._preview_timer.stop()
        for task in self._catalog_tasks | self._preview_tasks:
            task.cancel()
        if self._task is not None:
            self._task.cancel()

def _fill_combo(combo: QComboBox, items: list[str]) -> None:
    index = combo.currentIndex()
    combo.blockSignals(True)
    combo.clear()
    combo.addItems(items)
    combo.setCurrentIndex(max(0, index))
    combo.blockSignals(False)


if __name__ == "__main__":
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    raise SystemExit(run_standalone(JpegRenameTool))
