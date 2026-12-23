# -*- coding: utf-8 -*-
"""画像チャンネル変換、測定、ヒートマップ、バッチ出力のコア処理。"""
from __future__ import annotations

import csv
import math
import os
import re
import unicodedata
from collections import defaultdict
from pathlib import Path


TRANSFORMS = {
    "RGB_R": {"label": "RGB の R チャンネル", "minimum": 0.0, "maximum": 255.0, "unit": "値"},
    "RGB_G": {"label": "RGB の G チャンネル", "minimum": 0.0, "maximum": 255.0, "unit": "値"},
    "RGB_B": {"label": "RGB の B チャンネル", "minimum": 0.0, "maximum": 255.0, "unit": "値"},
    "HSV_H": {"label": "HSV の H チャンネル", "minimum": 0.0, "maximum": 255.0, "unit": "値"},
    "HSV_S": {"label": "HSV の S チャンネル", "minimum": 0.0, "maximum": 255.0, "unit": "値"},
    "HSV_V": {"label": "HSV の V チャンネル", "minimum": 0.0, "maximum": 255.0, "unit": "値"},
    "LAB_L": {"label": "Lab の L*（明度）", "minimum": 0.0, "maximum": 100.0, "unit": "L*"},
    "LAB_A": {"label": "Lab の a*（緑－赤）", "minimum": -128.0, "maximum": 127.0, "unit": "a*"},
    "LAB_B": {"label": "Lab の b*（青－黄）", "minimum": -128.0, "maximum": 127.0, "unit": "b*"},
    "Y": {"label": "Rec.709 の Y（相対輝度）", "minimum": 0.0, "maximum": 100.0, "unit": "%"},
}

SUMMARY_FIELDS = (
    "image", "measurement", "transform", "x_px", "y_px", "count", "mean", "median", "stddev",
    "variance", "minimum", "maximum", "range", "p05", "p95", "cv_percent",
    "status", "error",
)
PROFILE_FIELDS = ("image", "line", "sample", "distance_px", "x", "y", "value")
FIT_FIELDS = ("source", "series", "x_axis", "sample_count", "slope", "intercept", "r_squared")
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp"}
_MAX_CHUNK_PIXELS = 1_000_000


class MeasurementCancelled(RuntimeError):
    """A newer request or user action stopped a measurement task."""


def _check_cancelled(report):
    if report is not None and getattr(report, "cancelled", False):
        raise MeasurementCancelled("測定をキャンセルしました。")


def _linearize_srgb(rgb):
    import numpy as np

    rgb = np.asarray(rgb, dtype=np.float32) / 255.0
    return np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)


def _lab_from_rgb(rgb):
    import numpy as np

    linear = _linearize_srgb(rgb)
    matrix = np.array(
        [[0.4124564, 0.3575761, 0.1804375],
         [0.2126729, 0.7151522, 0.0721750],
         [0.0193339, 0.1191920, 0.9503041]],
        dtype=np.float32,
    )
    xyz = linear @ matrix.T
    xyz /= np.array([0.95047, 1.0, 1.08883], dtype=np.float32)
    delta = 6.0 / 29.0
    f = np.where(xyz > delta ** 3, np.cbrt(xyz), xyz / (3 * delta ** 2) + 4.0 / 29.0)
    fx, fy, fz = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    lightness = 116.0 * fy - 16.0
    a_axis = 500.0 * (fx - fy)
    b_axis = 200.0 * (fy - fz)
    return {"LAB_L": lightness, "LAB_A": a_axis, "LAB_B": b_axis}


def transform_rgb_array(rgb, transform):
    """Return a full-resolution float32 plane for one explicitly named transform."""
    import numpy as np
    from PIL import Image

    key = str(transform).upper()
    if key not in TRANSFORMS:
        raise ValueError(f"未対応の変換方式です: {transform}")
    rgb = np.asarray(rgb, dtype=np.uint8)
    if rgb.ndim != 3 or rgb.shape[2] != 3:
        raise ValueError("画像をRGB形式に変換できません。")
    if key.startswith("RGB_"):
        return rgb[:, :, {"RGB_R": 0, "RGB_G": 1, "RGB_B": 2}[key]].astype(np.float32)
    if key.startswith("HSV_"):
        hsv = np.asarray(Image.fromarray(rgb, mode="RGB").convert("HSV"), dtype=np.uint8)
        return hsv[:, :, {"HSV_H": 0, "HSV_S": 1, "HSV_V": 2}[key]].astype(np.float32)
    if key.startswith("LAB_"):
        return _lab_from_rgb(rgb)[key].astype(np.float32)
    linear = _linearize_srgb(rgb)
    y = (0.2126 * linear[:, :, 0] + 0.7152 * linear[:, :, 1] + 0.0722 * linear[:, :, 2]) * 100.0
    return y.astype(np.float32)


def _transform_image(image, transform, report=None):
    """Convert a PIL image in bounded row chunks to keep large photos usable."""
    import numpy as np

    key = str(transform).upper()
    if key not in TRANSFORMS:
        raise ValueError(f"未対応の変換方式です: {transform}")
    width, height = image.size
    plane = np.empty((height, width), dtype=np.float32)
    rows_per_chunk = max(1, min(512, _MAX_CHUNK_PIXELS // max(1, width)))
    if key.startswith("RGB_"):
        channel = {"RGB_R": 0, "RGB_G": 1, "RGB_B": 2}[key]
    elif key.startswith("HSV_"):
        channel = {"HSV_H": 0, "HSV_S": 1, "HSV_V": 2}[key]
    else:
        channel = None
    for top in range(0, height, rows_per_chunk):
        _check_cancelled(report)
        bottom = min(height, top + rows_per_chunk)
        chunk = np.asarray(image.crop((0, top, width, bottom)), dtype=np.uint8)
        if channel is not None and key.startswith("RGB_"):
            plane[top:bottom] = chunk[:, :, channel]
        elif channel is not None:
            from PIL import Image

            hsv = np.asarray(Image.fromarray(chunk, mode="RGB").convert("HSV"), dtype=np.uint8)
            plane[top:bottom] = hsv[:, :, channel]
        else:
            plane[top:bottom] = transform_rgb_array(chunk, key)
    return plane


def load_measurement_plane(path, transform, report=None):
    """Load and EXIF-orient one image, then derive the selected channel plane."""
    import numpy as np
    from PIL import Image, ImageOps

    _check_cancelled(report)
    path = str(path or "")
    if not os.path.isfile(path):
        raise ValueError(f"画像ファイルが見つかりません: {path or '(empty)'}")
    try:
        with Image.open(path) as source:
            oriented = ImageOps.exif_transpose(source)
            if "A" in oriented.getbands():
                rgba = oriented.convert("RGBA")
                image = Image.new("RGB", rgba.size, (255, 255, 255))
                image.paste(rgba, mask=rgba.getchannel("A"))
            else:
                image = oriented.convert("RGB")
            image.load()
            plane = _transform_image(image, transform, report)
    except Exception as exc:
        raise ValueError(f"画像を読み込めません: {os.path.basename(path)}\n{exc}") from exc
    _check_cancelled(report)
    return plane, {"path": path, "width": int(plane.shape[1]), "height": int(plane.shape[0]),
                   "transform": str(transform).upper()}


def display_gray8(plane, transform):
    """Map a numeric plane onto its documented display range without image-wise stretching."""
    import numpy as np

    metadata = TRANSFORMS[str(transform).upper()]
    lower, upper = float(metadata["minimum"]), float(metadata["maximum"])
    values = np.asarray(plane, dtype=np.float32)
    output = np.empty(values.shape, dtype=np.uint8)
    rows_per_chunk = max(1, min(512, _MAX_CHUNK_PIXELS // max(1, values.shape[1])))
    for top in range(0, values.shape[0], rows_per_chunk):
        rows = values[top:top + rows_per_chunk]
        scaled = (rows - lower) * (255.0 / (upper - lower))
        output[top:top + len(rows)] = np.clip(np.rint(scaled), 0, 255).astype(np.uint8)
    return output


def render_heatmap(plane, transform, low=None, high=None, gamma=1.0, palette="thermal", color_step=0.0):
    """Create a display-only heatmap; never modifies the numeric measurement plane."""
    import numpy as np

    meta = TRANSFORMS[str(transform).upper()]
    low = float(meta["minimum"] if low is None else low)
    high = float(meta["maximum"] if high is None else high)
    if not math.isfinite(low) or not math.isfinite(high) or high <= low:
        raise ValueError("熱図の表示範囲は上限を下限より大きくしてください。")
    gamma = float(gamma)
    if not math.isfinite(gamma) or gamma <= 0:
        raise ValueError("ガンマ値は0より大きくしてください。")
    color_step = float(color_step)
    if not math.isfinite(color_step) or color_step < 0:
        raise ValueError("色変化間隔は0以上で指定してください。")
    values = np.asarray(plane, dtype=np.float32)
    output = np.empty((*values.shape, 3), dtype=np.uint8)
    rows_per_chunk = max(1, min(512, _MAX_CHUNK_PIXELS // max(1, values.shape[1])))
    highest_bucket = (math.ceil(high / color_step - 1e-12) - 1) * color_step if color_step > 0 else None
    if palette == "gray":
        for top in range(0, values.shape[0], rows_per_chunk):
            rows = values[top:top + rows_per_chunk]
            if color_step > 0:
                clipped = np.clip(rows, low, high)
                rows = np.minimum(np.floor(clipped / color_step) * color_step, highest_bucket)
            normalized = np.clip((rows - low) / (high - low), 0.0, 1.0)
            gray = np.rint(np.power(normalized, 1.0 / gamma) * 255).astype(np.uint8)
            output[top:top + len(rows)] = gray[:, :, None]
        return output
    stops = np.array(
        [[8, 14, 60], [20, 72, 186], [0, 190, 220], [240, 235, 70], [246, 92, 20], [255, 245, 235]],
        dtype=np.float32,
    )
    for top in range(0, values.shape[0], rows_per_chunk):
        rows = values[top:top + rows_per_chunk]
        if color_step > 0:
            clipped = np.clip(rows, low, high)
            rows = np.minimum(np.floor(clipped / color_step) * color_step, highest_bucket)
        normalized = np.clip((rows - low) / (high - low), 0.0, 1.0)
        positions = np.power(normalized, 1.0 / gamma) * (len(stops) - 1)
        index = np.minimum(positions.astype(np.int32), len(stops) - 2)
        fraction = (positions - index)[:, :, None]
        rgb = stops[index] * (1.0 - fraction) + stops[index + 1] * fraction
        output[top:top + len(rows)] = np.clip(np.rint(rgb), 0, 255).astype(np.uint8)
    return output


def measure_statistics(values):
    """Summarize finite samples with robust percentiles and optional relative variation."""
    import numpy as np

    array = np.asarray(values, dtype=np.float32).reshape(-1)
    if not np.isfinite(array).all():
        array = array[np.isfinite(array)]
    if array.size == 0:
        raise ValueError("測定範囲に有効な画素がありません。")
    mean = float(array.mean(dtype=np.float64))
    stddev = float(array.std(ddof=0, dtype=np.float64))
    return {
        "count": int(array.size),
        "mean": mean,
        "median": float(np.median(array)),
        "stddev": stddev,
        "variance": float(array.var(ddof=0, dtype=np.float64)),
        "minimum": float(array.min()),
        "maximum": float(array.max()),
        "range": float(array.max() - array.min()),
        "p05": float(np.percentile(array, 5)),
        "p95": float(np.percentile(array, 95)),
        "cv_percent": float(stddev / abs(mean) * 100.0) if abs(mean) > 1e-12 else None,
    }


def linear_fit(x_values, y_values):
    """Return ordinary least-squares line parameters and R² for finite samples."""
    import numpy as np

    x = np.asarray(x_values, dtype=np.float64).reshape(-1)
    y = np.asarray(y_values, dtype=np.float64).reshape(-1)
    if x.size != y.size:
        raise ValueError("回帰のX値とY値の件数が一致しません。")
    keep = np.isfinite(x) & np.isfinite(y)
    x, y = x[keep], y[keep]
    if x.size < 2:
        return {"sample_count": int(x.size), "slope": None, "intercept": None, "r_squared": None}
    x_mean, y_mean = float(x.mean()), float(y.mean())
    centered_x = x - x_mean
    denominator = float(np.dot(centered_x, centered_x))
    if denominator <= 1e-15:
        return {"sample_count": int(x.size), "slope": None, "intercept": None, "r_squared": None}
    slope = float(np.dot(centered_x, y - y_mean) / denominator)
    intercept = float(y_mean - slope * x_mean)
    residual = y - (slope * x + intercept)
    total = float(np.dot(y - y_mean, y - y_mean))
    residual_sum = float(np.dot(residual, residual))
    r_squared = 1.0 if total <= 1e-15 and residual_sum <= 1e-15 else (
        1.0 - residual_sum / total if total > 1e-15 else 0.0
    )
    return {"sample_count": int(x.size), "slope": slope, "intercept": intercept,
            "r_squared": float(max(0.0, min(1.0, r_squared)))}


def build_fit_rows(result):
    """Create regression summaries for batch means and each line profile."""
    from pathlib import Path

    fit_rows = []
    summaries = [row for row in result.get("summary_rows", []) if row.get("status") == "OK"]
    by_measurement = defaultdict(list)
    image_order = {}
    for row in summaries:
        image = str(row.get("image", ""))
        if image not in image_order:
            image_order[image] = len(image_order) + 1
        by_measurement[str(row.get("measurement", "測定"))].append(row)
    for name, rows in by_measurement.items():
        fit = linear_fit([image_order[str(row.get("image", ""))] for row in rows],
                         [row.get("mean") for row in rows])
        if fit["slope"] is not None:
            fit_rows.append({"source": "一括測定", "series": name, "x_axis": "画像順", **fit})

    by_image = defaultdict(list)
    for row in summaries:
        if row.get("x_px") is not None:
            by_image[str(row.get("image", ""))].append(row)
    for image, rows in by_image.items():
        fit = linear_fit([row.get("x_px") for row in rows], [row.get("mean") for row in rows])
        if fit["slope"] is not None:
            fit_rows.append({"source": "画像内位置比較", "series": Path(image).name,
                             "x_axis": "画像X座標(px)", **fit})

    profiles = defaultdict(list)
    for row in result.get("profile_rows", []):
        key = (str(row.get("image", "")), str(row.get("line", "")))
        profiles[key].append(row)
    for (image, line), rows in profiles.items():
        rows.sort(key=lambda item: float(item.get("distance_px", 0.0)))
        fit = linear_fit([row.get("distance_px") for row in rows], [row.get("value") for row in rows])
        if fit["slope"] is not None:
            fit_rows.append({"source": "直線プロファイル", "series": f"{Path(image).name} / {line}",
                             "x_axis": "距離(px)", **fit})
    return fit_rows


def _box_samples(plane, center_x, center_y, size):
    import numpy as np

    width, height = plane.shape[1], plane.shape[0]
    cx, cy = int(round(float(center_x))), int(round(float(center_y)))
    if cx < 0 or cy < 0 or cx >= width or cy >= height:
        raise ValueError(f"測定点が画像の範囲外です（x={cx}, y={cy}）。")
    size = max(1, int(size))
    if size % 2 == 0:
        size += 1
    radius = size // 2
    x0, x1 = max(0, cx - radius), min(width, cx + radius + 1)
    y0, y1 = max(0, cy - radius), min(height, cy + radius + 1)
    if x0 >= x1 or y0 >= y1:
        raise ValueError(f"測定点が画像の範囲外です（x={cx}, y={cy}）。")
    return plane[y0:y1, x0:x1], (x0, y0, x1 - x0, y1 - y0)


def axis_aligned_line(line):
    """Project a scan line onto its nearest horizontal or vertical axis."""
    item = dict(line)
    x0, y0 = float(item["x0"]), float(item["y0"])
    x1, y1 = float(item["x1"]), float(item["y1"])
    if abs(x1 - x0) >= abs(y1 - y0):
        center_y = (y0 + y1) / 2.0
        item["y0"] = item["y1"] = center_y
    else:
        center_x = (x0 + x1) / 2.0
        item["x0"] = item["x1"] = center_x
    return item


def fixed_45_line(line, direction=None):
    """Keep a centered 45-degree line within the smaller image/ROI dimension."""
    item = dict(line)
    x0, y0 = float(item["x0"]), float(item["y0"])
    x1, y1 = float(item["x1"]), float(item["y1"])
    center_x, center_y = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    half_length = min(abs(x1 - x0), abs(y1 - y0)) / 2.0
    if half_length <= 0:
        return item
    line_type = str(direction or item.get("line_type") or "diagonal_down")
    if line_type == "diagonal_up":
        item.update({"x0": center_x - half_length, "y0": center_y + half_length,
                     "x1": center_x + half_length, "y1": center_y - half_length})
    else:
        line_type = "diagonal_down"
        item.update({"x0": center_x - half_length, "y0": center_y - half_length,
                     "x1": center_x + half_length, "y1": center_y + half_length})
    item["line_type"] = line_type
    return item


def normalize_scan_line(line):
    """Apply the requested line constraint while keeping free-angle lines intact."""
    item = dict(line)
    line_type = str(item.get("line_type") or "axis")
    if line_type == "free":
        return item
    if line_type in ("diagonal_up", "diagonal_down"):
        return fixed_45_line(item, line_type)
    return axis_aligned_line(item)


def _line_samples(plane, line, step_px=1, width_px=1):
    import numpy as np

    line = normalize_scan_line(line)
    x0, y0 = float(line["x0"]), float(line["y0"])
    x1, y1 = float(line["x1"]), float(line["y1"])
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy)
    if length < 1:
        raise ValueError("測定線が短すぎます。")
    step = max(1, int(step_px))
    width = max(1, int(width_px))
    distances = np.arange(0.0, length, float(step), dtype=np.float32)
    if distances.size == 0 or length - float(distances[-1]) > 1e-3:
        distances = np.append(distances, np.float32(length))
    ux, uy = dx / length, dy / length
    nx, ny = -uy, ux
    offsets = np.arange(width, dtype=np.float32) - (width - 1) / 2.0
    xs = np.rint(x0 + distances[:, None] * ux + offsets[None, :] * nx).astype(np.int64)
    ys = np.rint(y0 + distances[:, None] * uy + offsets[None, :] * ny).astype(np.int64)
    valid = (xs >= 0) & (xs < plane.shape[1]) & (ys >= 0) & (ys < plane.shape[0])
    safe_x = np.clip(xs, 0, plane.shape[1] - 1)
    safe_y = np.clip(ys, 0, plane.shape[0] - 1)
    sampled = plane[safe_y, safe_x].astype(np.float32)
    sampled[~valid] = np.nan
    counts = valid.sum(axis=1)
    values = np.divide(np.nansum(sampled, axis=1), counts,
                       out=np.full(len(distances), np.nan, dtype=np.float32), where=counts > 0)
    keep = counts > 0
    if not keep.any():
        raise ValueError("測定線が画像範囲と交差していません。")
    xs_center = x0 + distances * ux
    ys_center = y0 + distances * uy
    return [{"sample": int(i + 1), "distance_px": float(distances[i]),
             "x": float(xs_center[i]), "y": float(ys_center[i]), "value": float(values[i])}
            for i in range(len(distances)) if keep[i]]


def _scale_item(item, coordinate_mode, reference_size, target_size, kind):
    item = dict(item)
    if coordinate_mode == "normalized":
        target_w, target_h = target_size
        for key in ("x", "x0", "x1"):
            if key in item:
                item[key] = float(item[key]) * target_w
        for key in ("y", "y0", "y1"):
            if key in item:
                item[key] = float(item[key]) * target_h
        if "width" in item:
            item["width"] = float(item["width"]) * target_w
        if "height" in item:
            item["height"] = float(item["height"]) * target_h
    elif coordinate_mode != "pixel":
        raise ValueError("座標方式は pixel または normalized を指定してください。")
    return item


def measure_geometry(plane, recipe, reference_size=None):
    """Return summary rows and dense raw scan points for one transformed plane."""
    import numpy as np

    mode = recipe.get("geometry_mode", "area")
    items = list(recipe.get("geometry", []))
    width, height = plane.shape[1], plane.shape[0]
    reference_size = reference_size or recipe.get("reference_size") or (width, height)
    coordinate_mode = recipe.get("coordinate_mode", "pixel")
    if items and coordinate_mode == "pixel" and tuple(reference_size) != (width, height):
        raise ValueError(
            "画像サイズが固定ピクセル座標の測定方案と異なります。"
            f"（方案: {reference_size[0]}×{reference_size[1]} / 画像: {width}×{height}）"
        )
    if not items and mode == "area":
        items = [{"name": "全画像", "x": 0, "y": 0, "width": width, "height": height}]
    summaries, profile = [], []
    if not items:
        raise ValueError("測定点または測定線を設定してください。")
    for index, original in enumerate(items, 1):
        item = _scale_item(original, coordinate_mode, reference_size, (width, height), mode)
        name = str(item.get("name") or f"測定{index}")
        if mode == "area":
            position_x = float(item["x"]) + float(item["width"]) / 2.0
            position_y = float(item["y"]) + float(item["height"]) / 2.0
        elif mode == "points":
            position_x, position_y = float(item["x"]), float(item["y"])
        else:
            item = normalize_scan_line(item)
            position_x = (float(item["x0"]) + float(item["x1"])) / 2.0
            position_y = (float(item["y0"]) + float(item["y1"])) / 2.0
        if mode == "area":
            x0, y0 = int(math.floor(float(item["x"]))), int(math.floor(float(item["y"])))
            x1 = int(math.ceil(float(item["x"]) + float(item["width"])))
            y1 = int(math.ceil(float(item["y"]) + float(item["height"])))
            x0, y0, x1, y1 = max(0, x0), max(0, y0), min(width, x1), min(height, y1)
            if x1 <= x0 or y1 <= y0:
                raise ValueError(f"測定範囲 {name} が画像の範囲外です。")
            values = plane[y0:y1, x0:x1]
        elif mode == "points":
            values, box = _box_samples(plane, item["x"], item["y"], recipe.get("sample_size", 1))
            x0, y0, box_w, box_h = box
            item.update({"x": x0, "y": y0, "width": box_w, "height": box_h})
        elif mode == "lines":
            line_rows = _line_samples(plane, item, recipe.get("step_px", 1), recipe.get("line_width_px", 1))
            for row in line_rows:
                profile.append({"line": name, **row})
            values = np.asarray([row["value"] for row in line_rows], dtype=np.float32)
        else:
            raise ValueError("測定モードが正しくありません。")
        summaries.append({"measurement": name, "x_px": position_x, "y_px": position_y,
                          **measure_statistics(values)})
    return summaries, profile


def _ascii_stem(path):
    stem = Path(str(path)).stem
    stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode("ascii")
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_-.")
    return (stem[:64] or "image")


def _write_heatmap(path, plane, transform, recipe):
    from PIL import Image

    image = Image.fromarray(render_heatmap(
        plane, transform, recipe.get("heat_low"), recipe.get("heat_high"),
        recipe.get("heat_gamma", 1.0), recipe.get("heat_palette", "thermal"),
        color_step=recipe.get("heat_color_step", 0.0),
    ), mode="RGB")
    image.save(path, format="PNG")


def _unique_path(folder, filename):
    base = Path(filename)
    candidate = folder / base.name
    index = 2
    while candidate.exists():
        candidate = folder / f"{base.stem}_{index:02d}{base.suffix}"
        index += 1
    return candidate


def run_measurement_batch(report, paths, recipe, output_dir="", save_heatmaps=False):
    """Process images sequentially; a corrupt image becomes a failed row, not a batch abort."""
    from pathlib import Path

    paths = [str(path) for path in paths if str(path)]
    if not paths:
        raise ValueError("測定する画像がありません。")
    summary_rows, profile_rows, heatmap_paths, heatmap_errors = [], [], [], []
    for index, path in enumerate(paths, 1):
        _check_cancelled(report)
        if report is not None:
            report(f"画像を測定中 {index}/{len(paths)}: {os.path.basename(path)}")
        try:
            plane, info = load_measurement_plane(path, recipe.get("transform", "LAB_L"), report)
            summaries, profiles = measure_geometry(
                plane, recipe, reference_size=tuple(recipe.get("reference_size") or (info["width"], info["height"]))
            )
            for row in summaries:
                summary_rows.append({
                    "image": path, "transform": recipe.get("transform", "LAB_L"),
                    **row, "status": "OK", "error": "",
                })
            for row in profiles:
                profile_rows.append({"image": path, "transform": recipe.get("transform", "LAB_L"), **row})
        except MeasurementCancelled:
            raise
        except Exception as exc:
            summary_rows.append({
                "image": path, "measurement": "", "transform": recipe.get("transform", "LAB_L"),
                "count": 0, "mean": None, "median": None, "stddev": None, "variance": None,
                "minimum": None, "maximum": None, "range": None, "p05": None, "p95": None,
                "cv_percent": None, "status": "NG", "error": str(exc),
            })
            continue
        if save_heatmaps:
            try:
                if not output_dir:
                    raise ValueError("ヒートマップ保存先を指定してください。")
                folder = Path(output_dir).expanduser()
                folder.mkdir(parents=True, exist_ok=True)
                target = _unique_path(folder, f"{_ascii_stem(path)}_{recipe.get('transform', 'LAB_L')}_heatmap.png")
                _write_heatmap(target, plane, recipe.get("transform", "LAB_L"), recipe)
                heatmap_paths.append(str(target))
            except Exception as exc:
                heatmap_errors.append({"image": path, "error": str(exc)})
        if report is not None:
            report.cooperate()
    result = {"summary_rows": summary_rows, "profile_rows": profile_rows,
              "heatmap_paths": heatmap_paths, "heatmap_errors": heatmap_errors, "image_count": len(paths)}
    result["fit_rows"] = build_fit_rows(result)
    return result


def collect_image_paths(file_paths=(), folder="", recursive=False):
    """Resolve explicit files or a folder into a deterministic image list."""
    candidates = []
    for path in file_paths or ():
        path = str(path).strip()
        if path and Path(path).is_file() and Path(path).suffix.lower() in IMAGE_EXTENSIONS:
            candidates.append(str(Path(path).resolve()))
    if not candidates and folder:
        root = Path(folder).expanduser()
        if not root.is_dir():
            raise ValueError("画像フォルダーが見つかりません。")
        iterator = root.rglob("*") if recursive else root.iterdir()
        candidates.extend(str(path.resolve()) for path in iterator
                          if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS)
    unique = sorted(set(candidates), key=lambda p: (Path(p).name.casefold(), p.casefold()))
    if not unique:
        raise ValueError("対象フォルダーに画像がありません。")
    return unique


def _csv_value(value):
    return "" if value is None else value


def export_csv(result, path):
    """Export summaries, line samples, and regression statistics to CSV files."""
    path = Path(path)
    profile_path = path.with_name(path.stem + "_profiles.csv")
    fit_path = path.with_name(path.stem + "_fits.csv")
    for target, fields, rows in (
        (path, SUMMARY_FIELDS, result.get("summary_rows", [])),
        (profile_path, PROFILE_FIELDS, result.get("profile_rows", [])),
        (fit_path, FIT_FIELDS, result.get("fit_rows") or build_fit_rows(result)),
    ):
        with target.open("w", newline="", encoding="utf-8-sig") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow({key: _csv_value(row.get(key)) for key in fields})
    return str(path), str(profile_path), str(fit_path)


def export_excel(result, path):
    """Write measurement tables and real Excel scatter charts with openpyxl."""
    from openpyxl import Workbook
    from openpyxl.chart import ScatterChart, Reference, Series
    from openpyxl.chart.trendline import Trendline
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    path = Path(path)
    wb = Workbook()
    summary = wb.active
    summary.title = "測定結果"
    summary.append(["画像", "測定位置", "変換", "X座標(px)", "Y座標(px)", "画素数", "平均", "中央値", "標準偏差", "分散",
                    "最小", "最大", "極差", "P5", "P95", "変動係数(%)", "状態", "エラー"])
    rows = result.get("summary_rows", [])
    field_map = ("image", "measurement", "transform", "x_px", "y_px", "count", "mean", "median", "stddev",
                 "variance", "minimum", "maximum", "range", "p05", "p95", "cv_percent", "status", "error")
    for row in rows:
        summary.append([row.get(key) for key in field_map])
    profile = wb.create_sheet("直線データ")
    profile.append(["画像", "測定線", "標本番号", "距離(px)", "X(px)", "Y(px)", "測定値", "変換"])
    profile_source = result.get("profile_rows", [])
    for row in profile_source:
        profile.append([row.get("image"), row.get("line"), row.get("sample"), row.get("distance_px"),
                        row.get("x"), row.get("y"), row.get("value"), row.get("transform")])
    charts = wb.create_sheet("散布図")
    fit_sheet = wb.create_sheet("線形フィット")
    fit_sheet.append(["グラフ", "系列", "X軸", "標本数", "傾き", "切片", "R²"])
    fit_rows = result.get("fit_rows") or build_fit_rows(result)
    for row in fit_rows:
        fit_sheet.append([row.get("source"), row.get("series"), row.get("x_axis"), row.get("sample_count"),
                          row.get("slope"), row.get("intercept"), row.get("r_squared")])
    chart = ScatterChart()
    chart.title = "バッチ測定値"
    chart.x_axis.title = "画像順"
    chart.y_axis.title = "測定値"
    chart.style = 13
    measurement_names = list(dict.fromkeys(str(row.get("measurement", "")) for row in rows
                                            if row.get("status") == "OK"))
    image_names = list(dict.fromkeys(str(row.get("image", "")) for row in rows))
    chart_data = wb.create_sheet("グラフデータ")
    chart_data.append(["画像順", *measurement_names])
    value_lookup = {(str(row.get("image")), str(row.get("measurement"))): row.get("mean")
                    for row in rows if row.get("status") == "OK"}
    for image_index, image_name in enumerate(image_names, 1):
        chart_data.append([image_index, *[value_lookup.get((image_name, measurement))
                                         for measurement in measurement_names]])
    if measurement_names and image_names:
        x_values = Reference(chart_data, min_col=1, min_row=2, max_row=len(image_names) + 1)
        for column in range(2, len(measurement_names) + 2):
            y_values = Reference(chart_data, min_col=column, min_row=2, max_row=len(image_names) + 1)
            series = Series(y_values, x_values, title=measurement_names[column - 2])
            series.marker.symbol = "circle"
            series.marker.size = 5
            series.graphicalProperties.line.noFill = True
            series.trendline = Trendline(dispEq=True, dispRSqr=True)
            chart.series.append(series)
        chart.width, chart.height = 22, 12
        charts.add_chart(chart, "A1")
    if profile_source:
        profile_chart = ScatterChart()
        profile_chart.title = "直線走査プロファイル"
        profile_chart.x_axis.title = "距離(px)"
        profile_chart.y_axis.title = "測定値"
        profile_chart.style = 13
        grouped = defaultdict(list)
        for row_index, row in enumerate(profile_source, 2):
            grouped[(str(row.get("image", "")), str(row.get("line", "")))].append(row_index)
        for (image_name, line_name), indices in list(grouped.items())[:30]:
            xvalues = Reference(profile, min_col=4, min_row=indices[0], max_row=indices[-1])
            yvalues = Reference(profile, min_col=7, min_row=indices[0], max_row=indices[-1])
            series = Series(yvalues, xvalues, title=f"{Path(image_name).name} / {line_name}")
            series.marker.symbol = "circle"
            series.marker.size = 3
            series.trendline = Trendline(dispEq=True, dispRSqr=True)
            profile_chart.series.append(series)
        profile_chart.width, profile_chart.height = 22, 12
        charts.add_chart(profile_chart, "A26")
    for sheet in (summary, profile, chart_data, fit_sheet):
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="17365D")
            cell.alignment = Alignment(horizontal="center")
        for column in sheet.columns:
            letter = get_column_letter(column[0].column)
            if sheet is summary and letter == "A":
                sheet.column_dimensions[letter].width = 48
            else:
                sheet.column_dimensions[letter].width = min(30, max(12, max(len(str(c.value or "")) for c in column) + 2))
    profile.sheet_view.showGridLines = True
    chart_data.sheet_state = "hidden"
    wb.save(path)
    return str(path)
