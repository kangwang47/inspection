# -*- coding: utf-8 -*-
"""Pixel-level RGB / HSV channel comparison helpers.

This module deliberately imports Pillow and NumPy only when a comparison is
requested.  Both are already part of the application runtime; OpenCV is not
needed, so the OTA dependency fingerprint stays unchanged.
"""
from __future__ import annotations

import os
import re
import tempfile
import unicodedata


CHANNELS_BY_SPACE = {
    "RGB": ("R", "G", "B"),
    "HSV": ("H", "S", "V"),
}


class ComparisonCancelled(RuntimeError):
    """Internal signal used when a newer preview replaces an older request."""


def _check_cancelled(report):
    if report is not None and getattr(report, "cancelled", False):
        raise ComparisonCancelled("比較をキャンセルしました")


def _load_rgb_image(path, report=None):
    from PIL import Image, ImageOps

    _check_cancelled(report)
    if not path or not os.path.isfile(path):
        raise ValueError(f"画像ファイルが見つかりません: {path or '(empty)'}")
    try:
        with Image.open(path) as source:
            image = ImageOps.exif_transpose(source).convert("RGB")
            image.load()
        return image
    except Exception as exc:
        raise ValueError(f"画像を読み込めません: {os.path.basename(path)}\n{exc}") from exc


def _channels_for(image, color_space, cache):
    import numpy as np

    color_space = str(color_space).upper()
    if color_space not in CHANNELS_BY_SPACE:
        raise ValueError(f"未対応の色空間です: {color_space}")
    if color_space not in cache:
        encoded = image if color_space == "RGB" else image.convert("HSV")
        cache[color_space] = np.asarray(encoded, dtype=np.uint8)
    array = cache[color_space]
    return {name: array[:, :, index] for index, name in enumerate(CHANNELS_BY_SPACE[color_space])}


def difference_plane(
    plane_a,
    plane_b,
    *,
    channel_a="",
    channel_b="",
    absolute=True,
    amplification=1.0,
):
    """Return one uint8 difference plane; hue-to-hue uses circular distance.

    Pillow stores HSV hue on 0..255, so the cycle length is 256.  Different
    channel types use their normalized 0..255 channel values directly.
    Signed differences are centered at 128 for display and PNG output.
    """
    import numpy as np

    left = np.asarray(plane_a, dtype=np.int16)
    right = np.asarray(plane_b, dtype=np.int16)
    if left.shape != right.shape:
        raise ValueError("差分するチャンネルの画像サイズが一致しません。")
    if not np.isfinite(float(amplification)):
        raise ValueError("AMPには有限の数値を指定してください。")
    gain = max(0.0, min(20.0, float(amplification)))
    delta = left - right
    hue_pair = str(channel_a).upper() == "H" and str(channel_b).upper() == "H"
    if hue_pair:
        if absolute:
            magnitude = np.abs(delta)
            delta = np.minimum(magnitude, 256 - magnitude)
        else:
            delta = ((delta + 128) % 256) - 128
    elif absolute:
        delta = np.abs(delta)

    if absolute:
        visible = np.rint(delta.astype(np.float32) * gain)
    else:
        visible = np.rint(128.0 + delta.astype(np.float32) * gain)
    return np.clip(visible, 0, 255).astype(np.uint8)


def render_comparison(
    image_a_path,
    image_b_path,
    *,
    mode="single_image",
    channel_mode="single",
    space_a="RGB",
    space_b="RGB",
    channel_a="R",
    channel_b="G",
    absolute=True,
    amplification=1.0,
    report=None,
):
    """Build the two operand images and the composed difference result.

    ``full`` compares all three components by position (RGB:R↔HSV:H,
    RGB:G↔HSV:S, RGB:B↔HSV:V when the color spaces differ).  ``single``
    compares the selected component from each side.  Full-color previews show
    the source image; single-channel previews show the exact channel plane.
    """
    from PIL import Image
    import numpy as np

    if mode not in ("single_image", "two_images"):
        raise ValueError("比較対象は1枚または2枚の画像を選択してください。")
    if channel_mode not in ("single", "full"):
        raise ValueError("チャンネル構成が正しくありません。")
    if mode == "single_image":
        image_b_path = image_a_path

    _check_cancelled(report)
    if report is not None:
        report("画像を読み込み中...")

    image_cache = {}
    array_cache = {}

    def get_image(path):
        key = os.path.normcase(os.path.abspath(path))
        if key not in image_cache:
            image_cache[key] = _load_rgb_image(path, report)
            array_cache[key] = {}
        return key, image_cache[key]

    key_a, image_a = get_image(image_a_path)
    _check_cancelled(report)
    key_b, image_b = get_image(image_b_path)
    if image_a.size != image_b.size:
        width_a, height_a = image_a.size
        width_b, height_b = image_b.size
        raise ValueError(
            "画像Aと画像Bのサイズが違います。ピクセル単位で比較するため、"
            f"同じサイズにしてください（A: {width_a}×{height_a} / "
            f"B: {width_b}×{height_b}）。"
        )

    _check_cancelled(report)
    channels_a = _channels_for(image_a, space_a, array_cache[key_a])
    channels_b = _channels_for(image_b, space_b, array_cache[key_b])
    if channel_mode == "full":
        names_a = CHANNELS_BY_SPACE[str(space_a).upper()]
        names_b = CHANNELS_BY_SPACE[str(space_b).upper()]
        preview_a = image_a.copy()
        preview_b = image_b.copy()
    else:
        name_a = str(channel_a).upper()
        name_b = str(channel_b).upper()
        if name_a not in channels_a or name_b not in channels_b:
            raise ValueError("選択したチャンネルが色空間にありません。")
        names_a, names_b = (name_a,), (name_b,)
        preview_a = Image.fromarray(channels_a[name_a]).convert("RGB")
        preview_b = Image.fromarray(channels_b[name_b]).convert("RGB")

    if len(names_a) != len(names_b):
        raise ValueError("比較する両側のチャンネル数を一致させてください。")
    _check_cancelled(report)
    planes = [
        difference_plane(
            channels_a[left_name],
            channels_b[right_name],
            channel_a=left_name,
            channel_b=right_name,
            absolute=absolute,
            amplification=amplification,
        )
        for left_name, right_name in zip(names_a, names_b)
    ]
    if channel_mode == "full":
        difference = Image.fromarray(np.stack(planes, axis=-1)).convert("RGB")
    else:
        difference = Image.fromarray(planes[0]).convert("RGB")

    return {
        "image_a": preview_a,
        "image_b": preview_b,
        "difference": difference,
        "size": image_a.size,
        "channels_a": tuple(names_a),
        "channels_b": tuple(names_b),
        "mode": mode,
        "channel_mode": channel_mode,
        "space_a": str(space_a).upper(),
        "space_b": str(space_b).upper(),
        "absolute": bool(absolute),
        "amplification": float(amplification),
    }


def _ascii_stem(path):
    name = os.path.splitext(os.path.basename(str(path or "")))[0]
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    ascii_name = re.sub(r"[^A-Za-z0-9_-]+", "_", ascii_name).strip("_-.")
    return (ascii_name[:48] or "comparison")


def _output_names(params):
    mode = params.get("channel_mode", "single")
    space_a = str(params.get("space_a", "RGB")).upper()
    space_b = str(params.get("space_b", "RGB")).upper()
    if mode == "full":
        tag_a, tag_b = f"{space_a}_all", f"{space_b}_all"
    else:
        tag_a = f"{space_a}_{str(params.get('channel_a', 'R')).upper()}"
        tag_b = f"{space_b}_{str(params.get('channel_b', 'G')).upper()}"
    stem_a = _ascii_stem(params.get("image_a_path", ""))
    stem_b = _ascii_stem(params.get("image_b_path", ""))
    pair_stem = stem_a if params.get("mode") == "single_image" else f"{stem_a}_vs_{stem_b}"
    diff_kind = "abs" if params.get("absolute", True) else "signed"
    amp = str(params.get("amplification", 1)).rstrip("0").rstrip(".").replace(".", "p")
    return (
        f"{stem_a}_A_{tag_a}.png",
        f"{stem_b}_B_{tag_b}.png",
        f"{pair_stem}_Diff_{tag_a}_{tag_b}_{diff_kind}_x{amp or '0'}.png",
    )


def save_comparison_triplet(report, params, output_dir):
    """Recompute at full resolution and save all three images without overwrite."""
    from pathlib import Path

    if not output_dir:
        raise ValueError("保存先フォルダーを指定してください。")
    folder = Path(output_dir).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    result = render_comparison(**params, report=report)
    _check_cancelled(report)
    names = _output_names(params)
    suffix = 1
    while True:
        marker = "" if suffix == 1 else f"_{suffix:02d}"
        destinations = [folder / f"{Path(name).stem}{marker}.png" for name in names]
        reserved = []
        try:
            for destination in destinations:
                descriptor = os.open(
                    destination,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    0o666,
                )
                reserved.append(destination)
                os.close(descriptor)
            break
        except FileExistsError:
            for destination in reserved:
                try:
                    destination.unlink()
                except OSError:
                    pass
        except OSError:
            for destination in reserved:
                try:
                    destination.unlink()
                except OSError:
                    pass
            raise
        suffix += 1
    temporary = []
    try:
        for index, key in enumerate(("image_a", "image_b", "difference")):
            _check_cancelled(report)
            descriptor, temp_name = tempfile.mkstemp(
                prefix=".channel_difference_", suffix=".png", dir=str(folder)
            )
            os.close(descriptor)
            temp_path = Path(temp_name)
            temporary.append(temp_path)
            result[key].save(temp_path, format="PNG")
            if report is not None:
                report(f"{index + 1}/3枚を準備しました")
        for temp_path, destination in zip(temporary, destinations):
            _check_cancelled(report)
            os.replace(temp_path, destination)
        temporary.clear()
    except Exception:
        for path in temporary + destinations:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    return [str(path) for path in destinations]
