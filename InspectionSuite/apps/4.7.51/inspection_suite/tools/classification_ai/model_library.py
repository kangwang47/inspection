# -*- coding: utf-8 -*-
"""ConvNeXt 共享模型库 + 机种绑定。

默认共享目录会根据当前程序位置自动寻找：
<inspection_suite>/ConvNeXt_Global_ROI训练工具_*/models/<模型名>/

也可在GUI中选择其他 models 文件夹；选择结果会保存到用户配置。
旧版本保存的失效绝对路径会自动忽略。

每个模型目录至少：
    best_model.pt
可选：
    model_info.json
    result_summary.json
    training_history.csv
    embeddings.csv
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path

from core.paths import APP_DIR  # 冻结后定位EXE文件夹，不使用PyInstaller的 _internal 目录


def safe_model_name(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', "_", str(text).strip()).strip(" ._") or "model"


class ConvNeXtModelLibrary:
    # 不再写死 E:\\project2\...。默认模型库根据当前程序位置自动寻找。
    TRAINER_DIR_PREFIX = "ConvNeXt_Global_ROI"

    def __init__(self):
        base = Path(os.getenv("LOCALAPPDATA") or (Path.home() / ".inspection_image_ai"))
        self._settings_dir = base / "InspectionImageAI"
        self._settings_file = self._settings_dir / "model_library_path.json"
        self.root = self._load_root()
        self.root.mkdir(parents=True, exist_ok=True)

    @classmethod
    def _auto_root(cls) -> Path:
        """从当前程序位置自动找到训练工具共用的 models 目录。

        典型结构：
            inspection_suite/
              tools/classification_ai/model_library.py
              ConvNeXt_Global_ROI训练工具_v9_模型命名版/models/

        整个 inspection_suite 改名、移动盘符或复制到别的电脑都可以。
        """
        # 源码运行时为项目根；EXE 打包时为 exe 所在文件夹。
        # 不采用 __file__，避免 PyInstaller onedir 模式下误指向 _internal。
        app_root = APP_DIR

        # 先在软件根目录及其少量父目录中寻找现有训练工具。
        search_bases = [app_root]
        search_bases.extend(list(app_root.parents)[:2])
        seen = set()
        for base in search_bases:
            try:
                base = base.resolve()
            except Exception:
                pass
            key = str(base).lower()
            if key in seen or not base.is_dir():
                continue
            seen.add(key)

            # 兼容训练工具以后版本号变化，只要求文件夹以 ConvNeXt_Global_ROI 开头。
            try:
                trainers = sorted(
                    [d for d in base.iterdir()
                     if d.is_dir() and d.name.startswith(cls.TRAINER_DIR_PREFIX)],
                    key=lambda d: d.name.lower(),
                )
            except OSError:
                trainers = []

            for trainer in trainers:
                models = trainer / "models"
                if models.is_dir():
                    return models

        # 如果训练工具目录存在但 models 尚未创建，就在里面创建。
        try:
            trainers = sorted(
                [d for d in app_root.iterdir()
                 if d.is_dir() and d.name.startswith(cls.TRAINER_DIR_PREFIX)],
                key=lambda d: d.name.lower(),
            )
        except OSError:
            trainers = []
        if trainers:
            return trainers[0] / "models"

        # 最后的通用回退：软件根目录/models。
        return app_root / "models"

    def _load_root(self) -> Path:
        # 可用环境变量临时指定共享模型库，优先级最高。
        env_root = str(os.getenv("INSPECTION_MODEL_ROOT", "")).strip()
        if env_root:
            p = Path(env_root).expanduser()
            if p.is_dir():
                return p

        # 用户在 GUI 中手动选择过模型库时继续沿用；
        # 但旧版本保存的失效绝对路径不能再把程序卡死。
        try:
            if self._settings_file.is_file():
                data = json.loads(self._settings_file.read_text(encoding="utf-8-sig"))
                saved = str(data.get("model_root", "")).strip()
                if saved:
                    p = Path(saved).expanduser()
                    if p.is_dir():
                        return p
        except Exception:
            pass

        return self._auto_root()

    def set_root(self, folder) -> Path:
        """切换共享模型文件夹，并持久保存。"""
        root = Path(folder).expanduser()
        root.mkdir(parents=True, exist_ok=True)
        self.root = root
        self._settings_dir.mkdir(parents=True, exist_ok=True)
        self._settings_file.write_text(
            json.dumps({"model_root": str(root)}, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
        return root

    def model_dir(self, model_name: str) -> Path:
        return self.root / safe_model_name(model_name)

    def model_path(self, model_name: str) -> Path:
        """返回模型目录中的实际权重文件，兼容 best_model.pt 和命名 .pth/.pt。"""
        folder = self.model_dir(model_name)
        preferred = [
            folder / "best_model.pt",
            folder / f"{model_name}.pth",
            folder / f"{model_name}.pt",
        ]
        for p in preferred:
            if p.is_file():
                return p
        if folder.is_dir():
            candidates = sorted(
                [p for p in folder.iterdir()
                 if p.is_file() and p.suffix.lower() in {".pt", ".pth"}],
                key=lambda p: p.name.lower()
            )
            if candidates:
                return candidates[0]
        return folder / "best_model.pt"

    def info_path(self, model_name: str) -> Path:
        return self.model_dir(model_name) / "model_info.json"

    def list_models(self) -> list[str]:
        out = []
        if not self.root.exists():
            return out
        for p in self.root.iterdir():
            if p.is_dir():
                has_weight = any(
                    q.is_file() and q.suffix.lower() in {".pt", ".pth"}
                    for q in p.iterdir()
                )
                if has_weight:
                    out.append(p.name)
        return sorted(out, key=str.lower)

    def exists(self, model_name: str) -> bool:
        return self.model_path(model_name).is_file()

    def read_info(self, model_name: str) -> dict:
        path = self.info_path(model_name)
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def write_info(self, model_name: str, data: dict) -> Path:
        folder = self.model_dir(model_name)
        folder.mkdir(parents=True, exist_ok=True)
        payload = dict(data or {})
        payload["name"] = model_name
        payload["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        path = folder / "model_info.json"
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )
        return path

    def delete_model(self, model_name: str) -> None:
        folder = self.model_dir(model_name)
        if folder.is_dir():
            shutil.rmtree(folder)

    def summary_text(self, model_name: str) -> str:
        info = self.read_info(model_name)
        if not info:
            return model_name
        metrics = info.get("metrics", {}) or {}
        bits = [model_name]
        if info.get("architecture"):
            bits.append(str(info["architecture"]))
        if metrics.get("ng_recall") is not None:
            bits.append(f"NG Recall {float(metrics['ng_recall'])*100:.1f}%")
        if metrics.get("ok_recall") is not None:
            bits.append(f"OK Recall {float(metrics['ok_recall'])*100:.1f}%")
        return " | ".join(bits)
