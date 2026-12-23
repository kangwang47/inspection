# -*- coding: utf-8 -*-
from __future__ import annotations

import io
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Iterator

from PIL import Image, ImageOps

SUPPORTED_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".mpo"
}

EXIF_DATETIME_ORIGINAL = 36867
EXIF_DATETIME = 306


@dataclass(frozen=True)
class ImageMetadata:
    path: str
    filename: str
    source_dir: str
    capture_ts: float
    modified_ts: float
    imported_ts: float
    date_key: str
    year: int
    month: int
    day: int
    width: int | None = None
    height: int | None = None


def _first_frame(im: Image.Image) -> Image.Image:
    try:
        im.seek(0)
    except Exception:
        pass
    return ImageOps.exif_transpose(im)


def _parse_exif_datetime(value: object) -> datetime | None:
    if not value:
        return None
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8", "ignore")
        except Exception:
            return None
    text = str(value).strip().replace("\x00", "")
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def read_image_metadata(path: str | os.PathLike[str]) -> ImageMetadata:
    p = Path(path).expanduser().resolve()
    st = p.stat()
    modified_ts = st.st_mtime
    capture_dt: datetime | None = None
    width: int | None = None
    height: int | None = None

    # Image.open() mostly reads headers lazily; this lets us collect EXIF/date/size
    # without generating any preview or Excel output image.
    try:
        with Image.open(p) as im:
            width, height = im.size
            try:
                exif = im.getexif()
                capture_dt = _parse_exif_datetime(
                    exif.get(EXIF_DATETIME_ORIGINAL) or exif.get(EXIF_DATETIME)
                )
            except Exception:
                capture_dt = None
    except Exception:
        # The importer will keep only files with supported extensions. If Pillow
        # cannot parse a particular file, date grouping can still fall back to mtime.
        pass

    if capture_dt is None:
        capture_dt = datetime.fromtimestamp(modified_ts)

    capture_ts = capture_dt.timestamp()
    imported_ts = datetime.now().timestamp()
    return ImageMetadata(
        path=str(p),
        filename=p.name,
        source_dir=str(p.parent),
        capture_ts=capture_ts,
        modified_ts=modified_ts,
        imported_ts=imported_ts,
        date_key=capture_dt.strftime("%Y-%m-%d"),
        year=capture_dt.year,
        month=capture_dt.month,
        day=capture_dt.day,
        width=width,
        height=height,
    )


def iter_supported_files(
    inputs: Iterable[str | os.PathLike[str]],
    recursive: bool = True,
    excluded_roots: Iterable[str | os.PathLike[str]] = (),
) -> Iterator[str]:
    """Yield unique supported image files, preserving traversal order.

    ``excluded_roots`` is used by the GUI to prevent its own temporary drag-output
    directory from ever being imported back into the persistent library.
    """
    seen: set[str] = set()
    excluded: list[Path] = []
    for raw_root in excluded_roots:
        try:
            excluded.append(Path(raw_root).expanduser().resolve())
        except OSError:
            continue

    def is_excluded(candidate: Path) -> bool:
        try:
            resolved = candidate.resolve()
        except OSError:
            return False
        for root in excluded:
            try:
                if resolved == root or resolved.is_relative_to(root):
                    return True
            except (OSError, ValueError):
                continue
        return False
    for raw in inputs:
        p = Path(raw).expanduser()
        if not p.exists():
            continue
        if p.is_file():
            candidates = [p]
        else:
            pattern = "**/*" if recursive else "*"
            candidates = p.glob(pattern)

        for candidate in candidates:
            try:
                if is_excluded(candidate):
                    continue
                if not candidate.is_file() or candidate.suffix.lower() not in SUPPORTED_EXTENSIONS:
                    continue
                resolved = str(candidate.resolve())
            except OSError:
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            yield resolved


def make_preview_png_bytes(path: str | os.PathLike[str], max_edge: int) -> bytes:
    """Create a preview-only snapshot in memory. No permanent cache file is written."""
    if max_edge < 32:
        raise ValueError("max_edge must be >= 32")
    with Image.open(path) as im:
        im = _first_frame(im)
        if "A" in im.getbands():
            work = im.convert("RGBA")
        else:
            work = im.convert("RGB")
        work.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        work.save(buf, "PNG", optimize=False)
        return buf.getvalue()


def make_excel_drag_png(
    src: str | os.PathLike[str],
    dst: str | os.PathLike[str],
    target_height_px: int,
) -> tuple[int, int]:
    """
    Create one temporary PNG for dragging to Excel.

    Rule requested by the user:
      - height = configured value
      - width = proportional to original aspect ratio
      - no transparent padding/canvas is added
    """
    if target_height_px <= 0:
        raise ValueError("target_height_px must be positive")

    src_path = Path(src)
    dst_path = Path(dst)
    dst_path.parent.mkdir(parents=True, exist_ok=True)

    with Image.open(src_path) as im:
        im = _first_frame(im)
        if "A" in im.getbands():
            work = im.convert("RGBA")
        else:
            work = im.convert("RGB")

        if work.height <= 0 or work.width <= 0:
            raise ValueError("invalid image dimensions")

        target_width_px = max(1, round(work.width * target_height_px / work.height))
        resized = work.resize(
            (target_width_px, target_height_px),
            Image.Resampling.LANCZOS,
        )
        resized.save(dst_path, "PNG", dpi=(96, 96))
        return target_width_px, target_height_px


def make_original_drag_png(src, dst, width_cm=5.0, height_cm=5.0):
    """Fit original pixels in a physical box via PPI metadata; never resample."""
    if width_cm <= 0 or height_cm <= 0:
        raise ValueError('表示サイズは0より大きい値を指定してください')
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as original:
        image = _first_frame(original)
        image = image.convert('RGBA' if 'A' in image.getbands() or 'transparency' in image.info else 'RGB')
        ppi = max(image.width / (width_cm / 2.54), image.height / (height_cm / 2.54))
        image.save(dst, 'PNG', dpi=(ppi, ppi))
        return image.width, image.height, ppi


def make_composite_drag_png(sources, dst, width_cm=5.0, height_cm=5.0):
    """Compose four full-resolution images into one Excel-ready 2×2 PNG."""
    paths = [Path(path) for path in sources]
    if len(paths) != 4:
        raise ValueError('合成する画像を4枚選択してください')
    if width_cm <= 0 or height_cm <= 0:
        raise ValueError('表示サイズは0より大きい値を指定してください')

    dimensions = []
    for path in paths:
        with Image.open(path) as original:
            dimensions.append(_first_frame(original).size)

    cell_width = max(width for width, _height in dimensions)
    cell_height = max(height for _width, height in dimensions)
    canvas = Image.new('RGB', (cell_width * 2, cell_height * 2), 'white')
    try:
        for index, path in enumerate(paths):
            with Image.open(path) as original:
                frame = _first_frame(original)
                rgba = frame.convert('RGBA')
                image = Image.new('RGB', rgba.size, 'white')
                alpha = rgba.getchannel('A')
                image.paste(rgba, mask=alpha)
                x = (index % 2) * cell_width + (cell_width - image.width) // 2
                y = (index // 2) * cell_height + (cell_height - image.height) // 2
                canvas.paste(image, (x, y))
                image.close()
                alpha.close()
                rgba.close()

        ppi = max(canvas.width / (width_cm / 2.54), canvas.height / (height_cm / 2.54))
        destination = Path(dst)
        destination.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(destination, 'PNG', dpi=(ppi, ppi))
        return canvas.width, canvas.height, ppi
    finally:
        canvas.close()
