# -*- coding: utf-8 -*-
"""ConvNeXt 探针模型运行时。

同时兼容：
1. 旧版 4-Global 模型
   - 每个 Sample = 4 张整图
   - head 输入 = 768 * 4 = 3072

2. Global + ROI 模型
   - 例如每个 View = 1 Global + 3 ROI
   - 每个 Sample = 4 * 4 = 16 张
   - head 输入 = 768 * 16 = 12288

ROI 模型会自动读取模型同目录的 roi_config.json，并使用与训练端一致的：
- 完整探针定位
- 640x192 归一化
- Global + ROI 裁切
- ConvNeXt ImageNet normalize

因此主程序不需要手动区分旧模型/ROI模型。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import numpy as np
from PIL import Image

from PySide6.QtCore import QObject, Signal


# ----------------------------------------------------------------------
# ROI preprocessing — 与训练工具 / probe_roi_discovery_v3 保持一致
# ----------------------------------------------------------------------
def _locate_probe_bbox(im: Image.Image):
    rgb = np.asarray(im.convert("RGB"), dtype=np.float32)
    h, w, _ = rgb.shape

    mx = rgb.max(axis=2)
    mn = rgb.min(axis=2)
    mean = rgb.mean(axis=2)
    sat = mx - mn
    dist_white = np.sqrt(((255.0 - rgb) ** 2).sum(axis=2))

    gold = (sat > 16.0) & (mean > 70.0) & (dist_white > 38.0)
    if gold.sum() < 100:
        return (0, 0, im.width, im.height)

    ys, xs = np.where(gold)
    gx0 = int(np.quantile(xs, 0.01))
    gx1 = int(np.quantile(xs, 0.995)) + 1
    gy0 = int(np.quantile(ys, 0.02))
    gy1 = int(np.quantile(ys, 0.98)) + 1

    body_h = max(1, gy1 - gy0)
    band_y0 = max(0, gy0 - int(body_h * 0.18))
    band_y1 = min(h, gy1 + int(body_h * 0.18))

    band = rgb[band_y0:band_y1]
    band_mean = band.mean(axis=2)
    band_dist_white = np.sqrt(((255.0 - band) ** 2).sum(axis=2))
    foreground = (band_dist_white > 28.0) & (band_mean > 35.0)

    col_ratio = foreground.mean(axis=0)
    valid_cols = np.where(col_ratio > 0.055)[0]

    if len(valid_cols):
        right_candidates = valid_cols[
            valid_cols >= max(gx0, int(gx1 * 0.70))
        ]
        rx1 = int(right_candidates.max()) + 1 if len(right_candidates) else gx1
    else:
        rx1 = gx1

    pad_right = max(10, int((rx1 - gx0) * 0.035))
    x0 = max(0, gx0 - max(3, int((gx1 - gx0) * 0.015)))
    x1 = min(w, max(gx1, rx1) + pad_right)

    pad_y = max(5, int(body_h * 0.16))
    y0 = max(0, gy0 - pad_y)
    y1 = min(h, gy1 + pad_y)

    if x1 - x0 < 50 or y1 - y0 < 20:
        return (0, 0, im.width, im.height)

    return x0, y0, x1, y1


def _normalized_probe_with_geometry(im: Image.Image, size=(640, 192)):
    """返回归一化探针和从归一化画布映射回原图所需的几何信息。"""
    bbox = _locate_probe_bbox(im)
    crop = im.crop(bbox).convert("RGB")

    tw, th = size
    scale = min(tw / max(1, crop.width), th / max(1, crop.height))
    nw = max(1, int(round(crop.width * scale)))
    nh = max(1, int(round(crop.height * scale)))

    resized = crop.resize((nw, nh), Image.Resampling.BILINEAR)
    offset_x = 0
    offset_y = max(0, (th - nh) // 2)

    canvas = Image.new("RGB", (tw, th), (255, 255, 255))
    canvas.paste(resized, (offset_x, offset_y))

    geom = {
        "orig_w": int(im.width),
        "orig_h": int(im.height),
        "bbox": tuple(int(v) for v in bbox),
        "scale": float(scale),
        "canvas_w": int(tw),
        "canvas_h": int(th),
        "offset_x": int(offset_x),
        "offset_y": int(offset_y),
        "resized_w": int(nw),
        "resized_h": int(nh),
    }
    return canvas, geom


def _normalized_probe(im: Image.Image, size=(640, 192)) -> Image.Image:
    return _normalized_probe_with_geometry(im, size=size)[0]


def _build_roi_images(im: Image.Image, view_no: int, roi_config: dict | None):
    """返回训练时同顺序的 [Global, ROI1, ROI2, ...]。"""
    if not roi_config:
        return [im.convert("RGB")]

    size = tuple(roi_config.get("normalized_size", [640, 192]))
    norm = _normalized_probe(im, size=size)
    width, height = norm.size

    rois = roi_config.get("views", {}).get(str(view_no), [])

    global_img = norm.copy()
    if bool(roi_config.get("mask_roi_in_global", False)):
        from PIL import ImageDraw
        draw = ImageDraw.Draw(global_img)
        for roi in rois:
            x0 = max(0, min(width - 1, int(round(float(roi["x0"]) * width))))
            x1 = max(x0 + 1, min(width, int(round(float(roi["x1"]) * width))))
            draw.rectangle([x0, 0, x1, height], fill=(255, 255, 255))

    images = [global_img]
    for roi in rois:
        x0 = max(0, min(width - 1, int(round(float(roi["x0"]) * width))))
        x1 = max(x0 + 1, min(width, int(round(float(roi["x1"]) * width))))
        images.append(norm.crop((x0, 0, x1, height)))

    return images


def _canvas_point_to_original(geom: dict, x: float, y: float):
    """归一化画布像素坐标 -> 原图像素坐标。"""
    ox = float(geom.get("offset_x", 0))
    oy = float(geom.get("offset_y", 0))
    scale = max(1e-8, float(geom.get("scale", 1.0)))
    bx0, by0, bx1, by1 = geom["bbox"]

    # 白底 padding 区的点钳制到实际探针 crop 边缘。
    x = min(max(float(x), ox), ox + float(geom["resized_w"]) - 1.0)
    y = min(max(float(y), oy), oy + float(geom["resized_h"]) - 1.0)

    px = bx0 + (x - ox) / scale
    py = by0 + (y - oy) / scale

    px = min(max(px, 0.0), float(geom["orig_w"] - 1))
    py = min(max(py, 0.0), float(geom["orig_h"] - 1))
    return px, py


def _network_box_to_original_norm(slot_meta: dict, net_box, net_w: int, net_h: int):
    """网络输入中的框映射回原始 View，并返回 [0,1] 坐标。"""
    x0, y0, x1, y1 = [float(v) for v in net_box]
    ow = max(1.0, float(slot_meta["orig_w"]))
    oh = max(1.0, float(slot_meta["orig_h"]))

    # 旧4图模型：输入直接来自整张原图。
    if slot_meta.get("mode") == "raw":
        return [
            max(0.0, min(1.0, x0 / net_w)),
            max(0.0, min(1.0, y0 / net_h)),
            max(0.0, min(1.0, x1 / net_w)),
            max(0.0, min(1.0, y1 / net_h)),
        ]

    geom = slot_meta["geom"]
    cw = float(geom["canvas_w"])
    ch = float(geom["canvas_h"])

    if slot_meta.get("kind") == "roi":
        roi_x0 = float(slot_meta["roi_x0"]) * cw
        roi_x1 = float(slot_meta["roi_x1"]) * cw
        cx0 = roi_x0 + (x0 / net_w) * (roi_x1 - roi_x0)
        cx1 = roi_x0 + (x1 / net_w) * (roi_x1 - roi_x0)
    else:
        cx0 = (x0 / net_w) * cw
        cx1 = (x1 / net_w) * cw

    cy0 = (y0 / net_h) * ch
    cy1 = (y1 / net_h) * ch

    p0 = _canvas_point_to_original(geom, cx0, cy0)
    p1 = _canvas_point_to_original(geom, cx1, cy1)

    ax0, ax1 = sorted((p0[0], p1[0]))
    ay0, ay1 = sorted((p0[1], p1[1]))

    return [
        max(0.0, min(1.0, ax0 / ow)),
        max(0.0, min(1.0, ay0 / oh)),
        max(0.0, min(1.0, ax1 / ow)),
        max(0.0, min(1.0, ay1 / oh)),
    ]


def _saliency_circle_box(saliency):
    """把内部 saliency 压缩成一个直观的椭圆框，不向用户显示热力图。"""
    import torch
    import torch.nn.functional as F

    if saliency.ndim != 2:
        raise ValueError("saliency must be HxW")

    h, w = saliency.shape
    s = saliency.detach().float()

    # 抑制单像素噪声；横向窗口稍宽，更适合长条探针。
    kh = max(5, (h // 18) | 1)
    kw = max(9, (w // 28) | 1)
    smooth = F.avg_pool2d(
        s[None, None],
        kernel_size=(kh, kw),
        stride=1,
        padding=(kh // 2, kw // 2),
    )[0, 0]

    # 边缘 resize/padding 往往有伪梯度，轻微压掉。
    my = max(2, int(h * 0.025))
    mx = max(2, int(w * 0.015))
    smooth[:my, :] *= 0.25
    smooth[-my:, :] *= 0.25
    smooth[:, :mx] *= 0.25
    smooth[:, -mx:] *= 0.25

    flat_idx = int(torch.argmax(smooth).item())
    py = flat_idx // w
    px = flat_idx % w

    # 只在峰值附近估计“圈”的大小，避免多个远端热点连成巨大框。
    wx = max(24, int(w * 0.15))
    wy = max(14, int(h * 0.30))
    xa, xb = max(0, px - wx), min(w, px + wx + 1)
    ya, yb = max(0, py - wy), min(h, py + wy + 1)

    local = smooth[ya:yb, xa:xb]
    peak = float(local.max().item())
    if peak <= 1e-12:
        return [max(0, px-20), max(0, py-12), min(w, px+20), min(h, py+12)], 0.0

    threshold = max(
        float(torch.quantile(local.flatten(), 0.86).item()),
        peak * 0.50,
    )
    weights = torch.clamp(local - threshold, min=0.0)
    total = float(weights.sum().item())

    if total <= 1e-12:
        cx, cy = float(px), float(py)
        sx, sy = w * 0.035, h * 0.08
    else:
        yy, xx = torch.meshgrid(
            torch.arange(ya, yb, device=weights.device, dtype=weights.dtype),
            torch.arange(xa, xb, device=weights.device, dtype=weights.dtype),
            indexing="ij",
        )
        ww = weights
        denom = ww.sum().clamp_min(1e-12)
        cx = float((ww * xx).sum().item() / denom.item())
        cy = float((ww * yy).sum().item() / denom.item())
        vx = float((ww * (xx - cx) ** 2).sum().item() / denom.item())
        vy = float((ww * (yy - cy) ** 2).sum().item() / denom.item())
        sx = max(w * 0.025, min(w * 0.11, 2.2 * (vx ** 0.5)))
        sy = max(h * 0.055, min(h * 0.24, 2.2 * (vy ** 0.5)))

    # 操作员看的圈不能小到看不见，也不能大到失去意义。
    rx = max(16.0, min(w * 0.13, sx))
    ry = max(10.0, min(h * 0.26, sy))

    box = [
        max(0.0, cx - rx),
        max(0.0, cy - ry),
        min(float(w - 1), cx + rx),
        min(float(h - 1), cy + ry),
    ]

    concentration = min(1.0, max(0.0, peak / (float(smooth.mean().item()) + peak + 1e-12)))
    return box, concentration


class ConvNeXtRuntime(QObject):
    loaded = Signal(str, float, str, object)
    failed = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.model = None
        self.device = None
        self.transform = None
        self.model_path = ""
        self.saved_threshold = 0.5
        self.metadata = {}
        self.roi_config = None
        self.images_per_sample = 4
        self.images_per_view = 1
        self._lock = threading.Lock()
        self._loading = False

    @property
    def ready(self) -> bool:
        return self.model is not None and self.transform is not None

    def load_async(self, path: str) -> None:
        if self._loading:
            return
        self._loading = True
        threading.Thread(
            target=self._load_worker,
            args=(path,),
            daemon=True,
        ).start()

    def _load_worker(self, path: str) -> None:
        try:
            import torch
            import torch.nn as nn
            from torchvision import transforms
            from torchvision.models import convnext_tiny, ConvNeXt_Tiny_Weights

            device = torch.device(
                "cuda" if torch.cuda.is_available() else "cpu"
            )

            ckpt = torch.load(path, map_location=device, weights_only=False)
            if not isinstance(ckpt, dict):
                raise RuntimeError(
                    "選択したモデルファイルは学習ツールで作成されたチェックポイントではありません。"
                )

            state = (
                ckpt.get("model_state")
                or ckpt.get("model_state_dict")
                or ckpt.get("state_dict")
            )
            if state is None:
                raise RuntimeError("モデルにmodel_stateまたはstate_dictがありません。")

            if any(str(k).startswith("module.") for k in state):
                state = {
                    (k[7:] if str(k).startswith("module.") else k): v
                    for k, v in state.items()
                }

            # ConvNeXt-Tiny feature dim 固定为768。
            # 优先读 checkpoint 元数据；旧模型没有时，直接从 head.0.weight 反推。
            feat_dim = 768
            images_per_sample = int(ckpt.get("images_per_sample", 0) or 0)

            head0 = state.get("head.0.weight")
            if images_per_sample <= 0 and head0 is not None:
                in_features = int(head0.shape[1])
                if in_features % feat_dim != 0:
                    raise RuntimeError(
                        f"head.0.weightから入力数を推定できません："
                        f"in_features={in_features}, feat_dim={feat_dim}"
                    )
                images_per_sample = in_features // feat_dim

            if images_per_sample <= 0:
                images_per_sample = 4

            if images_per_sample % 4 != 0:
                raise RuntimeError(
                    f"モデルの入力数が不正です：images_per_sample={images_per_sample}。"
                    "4つのViewで割り切れる必要があります。"
                )

            images_per_view = images_per_sample // 4

            class FourViewConvNeXt(nn.Module):
                def __init__(
                    self,
                    dropout: float = 0.25,
                    images_per_sample: int = 4,
                ):
                    super().__init__()
                    self.backbone = convnext_tiny(weights=None)
                    fd = self.backbone.classifier[2].in_features
                    self.backbone.classifier[2] = nn.Identity()
                    self.feat_dim = fd
                    self.images_per_sample = int(images_per_sample)

                    self.head = nn.Sequential(
                        nn.Linear(fd * self.images_per_sample, 512),
                        nn.GELU(),
                        nn.Dropout(dropout),
                        nn.Linear(512, 128),
                        nn.GELU(),
                        nn.Dropout(dropout),
                        nn.Linear(128, 1),
                    )

                def extract_features(self, x):
                    b, n, c, h, w = x.shape
                    if n != self.images_per_sample:
                        raise RuntimeError(
                            f"モデルが期待するSampleあたりの入力数は{self.images_per_sample}枚ですが、"
                            f"{n}枚を受け取りました。"
                        )
                    f = self.backbone(x.reshape(b * n, c, h, w))
                    return f.reshape(b, n * self.feat_dim)

                def forward(self, x):
                    return self.head(self.extract_features(x)).squeeze(1)

            cfg = ckpt.get("config", {}) or {}
            dropout = float(cfg.get("dropout", 0.25))

            model = FourViewConvNeXt(
                dropout=dropout,
                images_per_sample=images_per_sample,
            ).to(device)

            model.load_state_dict(state, strict=True)
            model.eval()

            # ROI 模型必须读取训练时的 roi_config.json。
            roi_config = None
            roi_path = Path(path).with_name("roi_config.json")

            if images_per_view > 1:
                if not roi_path.is_file():
                    raise RuntimeError(
                        f"Global+ROIモデル（各View {images_per_view}枚の入力）ですが、"
                        f"モデルフォルダーにroi_config.jsonがありません：\n{roi_path}"
                    )

                roi_config = json.loads(
                    roi_path.read_text(encoding="utf-8-sig")
                )

                views = roi_config.get("views", {})
                expected_rois = images_per_view - 1
                counts = [
                    len(views.get(str(i), []))
                    for i in range(1, 5)
                ]

                if any(c != expected_rois for c in counts):
                    raise RuntimeError(
                        "ROI設定とモデル構造が一致しません："
                        f"モデルが各Viewに要求するROI数={expected_rois}、"
                        f"roi_configの実際の数={counts}"
                    )

            weights = ConvNeXt_Tiny_Weights.DEFAULT
            wtf = weights.transforms()
            mean = wtf.mean
            std = wtf.std

            image_h = int(cfg.get("image_h", 192))
            image_w = int(cfg.get("image_w", 560))

            tf = transforms.Compose([
                transforms.Resize(
                    (image_h, image_w),
                    antialias=True,
                ),
                transforms.ToTensor(),
                transforms.Normalize(mean=mean, std=std),
            ])

            threshold = ckpt.get("threshold")
            if threshold is None:
                summary_path = Path(path).with_name("result_summary.json")
                if summary_path.is_file():
                    try:
                        threshold = json.loads(
                            summary_path.read_text(
                                encoding="utf-8-sig"
                            )
                        ).get("threshold")
                    except Exception:
                        threshold = None

            threshold = float(0.5 if threshold is None else threshold)

            arch = str(
                ckpt.get(
                    "architecture",
                    "FourViewConvNeXtTiny_ROI_v1"
                    if images_per_view > 1
                    else "FourViewConvNeXtTiny_v1",
                )
            )

            self.model = model
            self.device = device
            self.transform = tf
            self.model_path = str(path)
            self.saved_threshold = threshold
            self.roi_config = roi_config
            self.images_per_sample = images_per_sample
            self.images_per_view = images_per_view

            self.metadata = {
                "architecture": arch,
                "model_name": ckpt.get(
                    "model_name",
                    Path(path).stem,
                ),
                "image_h": image_h,
                "image_w": image_w,
                "stage": ckpt.get("stage", ""),
                "epoch": ckpt.get("epoch", ""),
                "val_metrics": ckpt.get("val_metrics", {}),
                "images_per_sample": images_per_sample,
                "images_per_view": images_per_view,
                "roi_count": max(0, images_per_view - 1),
                "roi_config": str(roi_path) if roi_config else "",
            }

            self._loading = False
            self.loaded.emit(
                str(path),
                threshold,
                str(device),
                dict(self.metadata),
            )

        except Exception as exc:
            self._loading = False
            self.model = None
            self.roi_config = None
            self.failed.emit(
                f"{type(exc).__name__}: {exc}"
            )

    def _make_input_tensor_with_meta(self, paths: list[str]):
        import torch

        if len(paths) != 4:
            raise RuntimeError("4つのView画像をすべて指定してください。")

        tensors = []
        slot_meta = []

        for view_no, path in enumerate(paths, start=1):
            if not path or not os.path.isfile(path):
                raise FileNotFoundError(path)

            with Image.open(path) as src:
                im = src.convert("RGB")
                orig_w, orig_h = im.size

                if not self.roi_config:
                    sub_images = [im]
                    metas = [{
                        "view_index": view_no - 1,
                        "kind": "global",
                        "roi_index": 0,
                        "mode": "raw",
                        "orig_w": orig_w,
                        "orig_h": orig_h,
                    }]
                else:
                    size = tuple(self.roi_config.get("normalized_size", [640, 192]))
                    norm, geom = _normalized_probe_with_geometry(im, size=size)
                    width, height = norm.size
                    rois = self.roi_config.get("views", {}).get(str(view_no), [])

                    global_img = norm.copy()
                    if bool(self.roi_config.get("mask_roi_in_global", False)):
                        from PIL import ImageDraw
                        draw = ImageDraw.Draw(global_img)
                        for roi in rois:
                            gx0 = max(0, min(width - 1, int(round(float(roi["x0"]) * width))))
                            gx1 = max(gx0 + 1, min(width, int(round(float(roi["x1"]) * width))))
                            draw.rectangle([gx0, 0, gx1, height], fill=(255, 255, 255))

                    sub_images = [global_img]
                    metas = [{
                        "view_index": view_no - 1,
                        "kind": "global",
                        "roi_index": 0,
                        "mode": "normalized",
                        "orig_w": orig_w,
                        "orig_h": orig_h,
                        "geom": geom,
                    }]

                    for roi_idx, roi in enumerate(rois, start=1):
                        rx0 = max(0, min(width - 1, int(round(float(roi["x0"]) * width))))
                        rx1 = max(rx0 + 1, min(width, int(round(float(roi["x1"]) * width))))
                        sub_images.append(norm.crop((rx0, 0, rx1, height)))
                        metas.append({
                            "view_index": view_no - 1,
                            "kind": "roi",
                            "roi_index": roi_idx,
                            "mode": "normalized",
                            "roi_x0": float(roi["x0"]),
                            "roi_x1": float(roi["x1"]),
                            "orig_w": orig_w,
                            "orig_h": orig_h,
                            "geom": geom,
                        })

                if len(sub_images) != self.images_per_view:
                    raise RuntimeError(
                        f"View{view_no}では{self.images_per_view}枚"
                        f"（Global+ROI）が必要ですが、{len(sub_images)}枚が生成されました。"
                    )

                for sub_im, meta in zip(sub_images, metas):
                    tensors.append(self.transform(sub_im.convert("RGB")))
                    slot_meta.append(meta)

        if len(tensors) != self.images_per_sample:
            raise RuntimeError(
                f"モデルはSampleあたり{self.images_per_sample}枚の入力を想定していますが、"
                f"{len(tensors)}枚が生成されました。"
            )

        x = torch.stack(tensors, dim=0).unsqueeze(0).to(self.device)
        return x, slot_meta

    def _make_input_tensor(self, paths: list[str]):
        return self._make_input_tensor_with_meta(paths)[0]

    def _gradient_localizations(
        self,
        x,
        slot_meta,
        view_labels,
        view_scores,
        suspect_index: int,
        slot_drops,
    ):
        """用输入梯度在最高贡献 ROI/Global 内找一个直观的疑似位置圈。"""
        import torch

        # 只在 Group/逐View 已经可疑时画圈；OK 页面不乱画红圈。
        target_views = [
            i for i, lab in enumerate(view_labels)
            if str(lab).upper() == "NG"
        ]
        if not target_views and view_labels:
            return []

        # 最多画两个 View，避免界面满屏都是红圈。
        target_views = sorted(
            target_views,
            key=lambda i: float(view_scores[i]) if i < len(view_scores) else 0.0,
            reverse=True,
        )[:2]

        if not target_views:
            return []

        xg = x.detach().clone().requires_grad_(True)
        self.model.zero_grad(set_to_none=True)

        with torch.enable_grad():
            logit = self.model(xg).sum()
            logit.backward()

        grad = xg.grad
        if grad is None:
            return []

        slots_per_view = self.images_per_view
        results = []

        for view_idx in target_views:
            s0 = view_idx * slots_per_view
            s1 = s0 + slots_per_view

            local_drops = [
                float(slot_drops[j]) if j < len(slot_drops) else 0.0
                for j in range(s0, s1)
            ]

            # 优先使用真正对NG分数有正贡献的slot。
            if any(d > 0 for d in local_drops):
                local_slot = max(range(len(local_drops)), key=lambda j: local_drops[j])
            else:
                # 如果消融解释出现全负，ROI模型仍优先选最强ROI，而不是硬画Global。
                if slots_per_view > 1:
                    local_slot = max(
                        range(1, slots_per_view),
                        key=lambda j: local_drops[j]
                    )
                else:
                    local_slot = 0

            slot = s0 + local_slot
            meta = slot_meta[slot]

            # grad*input 比纯梯度更能压掉无意义背景响应。
            sal = (grad[0, slot] * xg.detach()[0, slot]).abs().mean(dim=0)
            net_box, concentration = _saliency_circle_box(sal)

            rect_norm = _network_box_to_original_norm(
                meta,
                net_box,
                net_w=int(xg.shape[-1]),
                net_h=int(xg.shape[-2]),
            )

            kind = str(meta.get("kind", "global"))
            roi_index = int(meta.get("roi_index", 0))
            view_score = float(view_scores[view_idx]) if view_idx < len(view_scores) else 0.0

            # 显示给人的置信数字仍以 View NG score 为主。
            results.append({
                "view_index": int(view_idx),
                "slot_index": int(slot),
                "kind": kind,
                "roi_index": roi_index,
                "source": "Global" if kind == "global" else f"ROI{roi_index}",
                "rect_norm": [float(v) for v in rect_norm],
                "center_norm": [
                    float((rect_norm[0] + rect_norm[2]) * 0.5),
                    float((rect_norm[1] + rect_norm[3]) * 0.5),
                ],
                "view_score": view_score,
                "slot_drop": float(local_drops[local_slot]),
                "saliency_concentration": float(concentration),
                "primary": bool(view_idx == suspect_index),
                "method": "gradient-circle-v1",
            })

        return results


    def predict(
        self,
        paths: list[str],
        threshold: float | None = None,
        gray_margin: float = 0.0,
        explain_views: bool = True,
        localize_defects: bool = True,
    ) -> dict:
        """
        推理 + View贡献解释。

        ROI模型的 Leave-One-View-Out：
        一次遮掉该 View 的 Global + 全部 ROI 特征，
        而不是只遮掉其中一张。
        """
        if not self.ready:
            raise RuntimeError("ConvNeXtモデルが読み込まれていません。")

        import torch

        x, slot_meta = self._make_input_tensor_with_meta(paths)

        thr = (
            self.saved_threshold
            if threshold is None
            else float(threshold)
        )
        margin = max(0.0, float(gray_margin))

        with self._lock, torch.inference_mode():
            b, n, c, h, w = x.shape

            vf = self.model.backbone(
                x.reshape(b * n, c, h, w)
            )
            fused = vf.reshape(
                b,
                n * self.model.feat_dim,
            )

            group_score = float(
                torch.sigmoid(
                    self.model.head(fused).squeeze(1)
                ).item()
            )

            # 每一张输入(Global/ROI)单独消融，得到哪个局部最推动NG判断。
            d = self.model.feat_dim
            slot_drops = [0.0] * n
            slot_ablated_scores = [group_score] * n
            for slot_idx in range(n):
                z = fused.clone()
                f0 = slot_idx * d
                f1 = f0 + d
                z[:, f0:f1] = 0
                p = float(
                    torch.sigmoid(
                        self.model.head(z).squeeze(1)
                    ).item()
                )
                slot_ablated_scores[slot_idx] = p
                slot_drops[slot_idx] = group_score - p

            drops = [0.0] * 4
            ablated_scores = [group_score] * 4
            relative = [0.0] * 4

            if explain_views:
                d = self.model.feat_dim
                slots_per_view = self.images_per_view

                for view_idx in range(4):
                    z = fused.clone()

                    slot0 = view_idx * slots_per_view
                    slot1 = slot0 + slots_per_view

                    f0 = slot0 * d
                    f1 = slot1 * d

                    # 整个View（Global + 该View所有ROI）一起遮掉
                    z[:, f0:f1] = 0

                    p = float(
                        torch.sigmoid(
                            self.model.head(z).squeeze(1)
                        ).item()
                    )

                    ablated_scores[view_idx] = p
                    drops[view_idx] = group_score - p

                positive = [max(0.0, d) for d in drops]
                mx = max(positive) if positive else 0.0

                if mx > 1e-12:
                    relative = [
                        value / mx
                        for value in positive
                    ]
                else:
                    best = max(
                        range(4),
                        key=lambda i: drops[i],
                    )
                    relative = [
                        1.0 if i == best else 0.0
                        for i in range(4)
                    ]

            # 现阶段逐View仍是“贡献疑似度”，不是独立监督分类概率。
            view_scores = [
                group_score * r
                for r in relative
            ]

            suspect_index = (
                max(
                    range(4),
                    key=lambda i: view_scores[i],
                )
                if view_scores
                else 0
            )

            # 保持业务显示一致：
            # 如果Group已经NG，至少让最高疑点View继承Group score。
            if group_score >= thr and view_scores:
                view_scores[suspect_index] = max(
                    view_scores[suspect_index],
                    group_score,
                )

            view_labels = []

            for score in view_scores:
                if margin > 0 and abs(score - thr) <= margin:
                    view_labels.append("GRAY")
                else:
                    view_labels.append(
                        "NG" if score >= thr else "OK"
                    )

            # 4图全部OK才Group OK；任意View NG则Group NG。
            if any(v == "NG" for v in view_labels):
                label = "NG"
            elif any(v == "GRAY" for v in view_labels):
                label = "GRAY"
            else:
                label = "OK"

            highlighted = [
                i
                for i, lab in enumerate(view_labels)
                if lab == "NG"
            ]

            gray_highlighted = []
            if not highlighted and label == "GRAY":
                gray_highlighted = [suspect_index]

        localizations = []
        if localize_defects and label == "NG":
            try:
                with self._lock:
                    localizations = self._gradient_localizations(
                        x=x,
                        slot_meta=slot_meta,
                        view_labels=view_labels,
                        view_scores=view_scores,
                        suspect_index=suspect_index,
                        slot_drops=slot_drops,
                    )
            except Exception:
                # 定位属于解释层，失败时不能影响主OK/NG判定。
                localizations = []

        # 每View的Global/ROI贡献，便于界面显示“View4 / ROI3”。
        slot_details = []
        for slot_idx, meta in enumerate(slot_meta):
            slot_details.append({
                "slot_index": slot_idx,
                "view_index": int(meta.get("view_index", 0)),
                "kind": str(meta.get("kind", "global")),
                "roi_index": int(meta.get("roi_index", 0)),
                "source": (
                    "Global"
                    if str(meta.get("kind", "global")) == "global"
                    else f"ROI{int(meta.get('roi_index', 0))}"
                ),
                "drop": float(slot_drops[slot_idx]) if slot_idx < len(slot_drops) else 0.0,
                "ablated_score": (
                    float(slot_ablated_scores[slot_idx])
                    if slot_idx < len(slot_ablated_scores)
                    else group_score
                ),
            })

        return {
            "score": group_score,
            "threshold": thr,
            "gray_margin": margin,
            "binary": "NG" if label == "NG" else "OK",
            "label": label,
            "relative": relative,
            "drops": drops,
            "ablated_scores": ablated_scores,
            "view_scores": view_scores,
            "view_labels": view_labels,
            "highlighted": highlighted,
            "gray_highlighted": gray_highlighted,
            "suspect_index": suspect_index,
            "images_per_sample": self.images_per_sample,
            "images_per_view": self.images_per_view,
            "roi_count": max(0, self.images_per_view - 1),
            "slot_details": slot_details,
            "localizations": localizations,
        }
