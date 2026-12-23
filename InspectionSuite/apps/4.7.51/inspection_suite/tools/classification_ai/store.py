# -*- coding: utf-8 -*-
"""機種登録・モデル・学習記録の保存場所（原版【模块10】の設定まわり）。

置き場所・ファイル名・中身の形は原版と同じなので、原版で作った
機種設定・モデル・学習記録をそのまま読める。

  %LOCALAPPDATA%/InspectionImageAI/
    machine_registry.json                  機種一覧・フォルダ・区域設定
    models/<機種>/<モデル名>.joblib        学習済みモデル
    models/<機種>/learning_history.json    学習記録
    models/<機種>/difference_library.pkl   差分テンプレート庫

画面には依存しないので、単体でテストできる。
"""

from __future__ import annotations

import json
import os
import pickle
import re
import shutil
import time
import zipfile
from pathlib import Path

from core import lazy
from core.paths import data_path as app_path

__all__ = ["AiStore", "safe_name"]

REGISTRY_FOLDER = "InspectionImageAI"
REGISTRY_FILE = "machine_registry.json"
UI_SETTINGS_FILE = "image_classification_ui_state.json"
HISTORY_FILE = "learning_history.json"
DIFFERENCE_LIBRARY_FILE = "difference_library.pkl"

HISTORY_LIMIT = 5000


def safe_name(text: str) -> str:
    """ファイル名に使えない文字を潰す（原版と同じ）。"""
    return re.sub(r'[\\/:*?"<>|]+', "_", str(text).strip()).strip(" ._") or "未設定"


class AiStore:
    """機種・モデル・学習記録の読み書き。"""

    def __init__(self):
        self.machine = ""
        self.side = "A"
        self.machine_names: list[str] = []
        self.machine_folders: dict[str, str] = {}
        self.feature_regions: dict[str, list] = {}
        self.convnext_model_map: dict[str, str] = {}
        self.ui: dict = {}
        self.learning_history: list[dict] = []

    # -- 置き場所 ----------------------------------------------------------
    @staticmethod
    def registry_dir() -> str:
        base = os.getenv("LOCALAPPDATA") or os.path.join(str(Path.home()), ".inspection_image_ai")
        path = os.path.join(base, REGISTRY_FOLDER)
        os.makedirs(path, exist_ok=True)
        return path

    @classmethod
    def registry_path(cls) -> str:
        return os.path.join(cls.registry_dir(), REGISTRY_FILE)

    @staticmethod
    def ui_path() -> str:
        # 原版はスクリプトと同じ場所に置いていたので、それに合わせる
        return app_path(UI_SETTINGS_FILE)

    @staticmethod
    def normalize_side(side: str | None) -> str:
        value = str(side or "A").strip().upper()
        return value if value in ("A", "B") else "A"

    def machine_key(
        self,
        machine: str | None = None,
        side: str | None = None,
    ) -> str:
        """机种+侧别的稳定键，例如 ``10-079::A``。"""
        name = str(machine if machine is not None else self.machine).strip()
        if not name:
            return ""
        resolved_side = self.normalize_side(side if side is not None else self.side)
        return f"{name}::{resolved_side}"

    def _legacy_or_side_value(self, mapping: dict, machine=None, side=None, default=None):
        """优先读 A/B 新键；不存在时兼容旧版只按机种保存的数据。"""
        name = str(machine if machine is not None else self.machine).strip()
        key = self.machine_key(name, side)
        if key in mapping:
            return mapping[key]
        if name in mapping:
            return mapping[name]
        return default

    def model_dir(self, machine: str | None = None, side: str | None = None) -> str:
        name = safe_name(self.machine_key(machine, side))
        path = os.path.join(self.registry_dir(), "models", name)
        os.makedirs(path, exist_ok=True)
        return path

    def model_path(self, model_name: str) -> str:
        return os.path.join(self.model_dir(), safe_name(model_name) + ".joblib")

    def history_path(self) -> str:
        return os.path.join(self.model_dir(), HISTORY_FILE)

    def difference_library_path(self) -> str:
        return os.path.join(self.model_dir(), DIFFERENCE_LIBRARY_FILE)

    # -- 機種設定 ----------------------------------------------------------
    def load_settings(self) -> None:
        try:
            self.ui = (json.loads(Path(self.ui_path()).read_text(encoding="utf-8-sig"))
                       if os.path.isfile(self.ui_path()) else {})
        except Exception:
            self.ui = {}
        try:
            data = (json.loads(Path(self.registry_path()).read_text(encoding="utf-8-sig"))
                    if os.path.isfile(self.registry_path()) else {})
        except Exception:
            data = {}
        self.machine_names = list(data.get("machines", []))
        self.machine_folders = dict(data.get("folders", {}))
        self.feature_regions = dict(data.get("feature_regions", {}))
        self.convnext_model_map = dict(data.get("convnext_model_map", {}))
        self.side = self.normalize_side(self.ui.get("active_side", "A"))

    def save_settings(self, root_dir: str = "") -> None:
        if self.machine and root_dir:
            self.machine_folders[self.machine_key()] = root_dir
        registry = {
            "version": 2,
            "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "machines": self.machine_names,
            "folders": self.machine_folders,
            "feature_regions": self.feature_regions,
            "convnext_model_map": self.convnext_model_map,
        }
        self.ui["active"] = self.machine
        self.ui["active_side"] = self.normalize_side(self.side)
        Path(self.registry_path()).write_text(
            json.dumps(registry, ensure_ascii=False, indent=2), encoding="utf-8")
        Path(self.ui_path()).write_text(
            json.dumps(self.ui, ensure_ascii=False, indent=2), encoding="utf-8")

    # -- ConvNeXt共享模型绑定 ---------------------------------------------
    def bound_convnext_model(
        self,
        machine: str | None = None,
        side: str | None = None,
    ) -> str:
        value = self._legacy_or_side_value(
            self.convnext_model_map, machine, side, default=""
        )
        return str(value or "")

    def bind_convnext_model(
        self,
        model_name: str,
        machine: str | None = None,
        side: str | None = None,
        root_dir: str = "",
    ) -> None:
        name = str(machine if machine is not None else self.machine).strip()
        key = self.machine_key(name, side)
        if not key:
            return
        if model_name:
            self.convnext_model_map[key] = str(model_name)
        else:
            self.convnext_model_map.pop(key, None)
        self.save_settings(root_dir)

    def folder_for(
        self,
        machine: str | None = None,
        side: str | None = None,
    ) -> str:
        value = self._legacy_or_side_value(
            self.machine_folders, machine, side, default=""
        )
        return str(value or "")

    def regions_for(self, machine: str | None = None) -> list[dict]:
        """その機種の区域設定。旧設定との互換は regions.normalize_regions が担当。"""
        from .regions import normalize_regions
        name = machine if machine is not None else self.machine
        value = self._legacy_or_side_value(
            self.feature_regions, name, self.side, default=[]
        )
        return normalize_regions(value)

    def set_regions(self, regions, reference_size=None, reference_path="") -> None:
        key = self.machine_key()
        self.feature_regions[key] = regions
        self.feature_regions[key + "_coordinate_meta"] = {
            "reference_size": list(reference_size or []),
            "reference_path": reference_path,
            "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def clear_regions(self) -> None:
        key = self.machine_key()
        self.feature_regions.pop(key, None)
        self.feature_regions.pop(key + "_coordinate_meta", None)

    # -- モデル一覧 --------------------------------------------------------
    def model_names(self) -> list[str]:
        if not self.machine:
            return []
        folder = self.model_dir()
        if not os.path.isdir(folder):
            return []
        return sorted(os.path.splitext(x)[0] for x in os.listdir(folder)
                      if x.lower().endswith(".joblib"))

    def save_model(self, model_name: str, payload: dict) -> str | None:
        """joblib でモデルを保存する。joblib が無ければ何もしない。"""
        if not lazy.ensure_joblib() or not self.machine:
            return None
        path = self.model_path(model_name)
        lazy.joblib.dump(payload, path, compress=3)
        return path

    def load_model(self, model_name: str) -> dict | None:
        if not lazy.ensure_joblib() or not model_name:
            return None
        path = self.model_path(model_name)
        if not os.path.isfile(path):
            return None
        return lazy.joblib.load(path)

    def delete_model(self, model_name: str) -> None:
        try:
            os.remove(self.model_path(model_name))
        except FileNotFoundError:
            pass

    # -- 差分テンプレート庫 -------------------------------------------------
    def save_difference_library(self, library: dict) -> str:
        path = self.difference_library_path()
        with open(path, "wb") as f:
            pickle.dump(library, f, protocol=pickle.HIGHEST_PROTOCOL)
        return path

    def load_difference_library(self) -> dict:
        path = self.difference_library_path()
        if not os.path.isfile(path):
            raise RuntimeError("差分テンプレート庫がまだ作られていません。")
        with open(path, "rb") as f:
            return pickle.load(f)

    # -- 学習記録 ----------------------------------------------------------
    def load_history(self) -> None:
        try:
            data = json.loads(Path(self.history_path()).read_text(encoding="utf-8-sig"))
            self.learning_history = data if isinstance(data, list) else []
        except Exception:
            self.learning_history = []

    def save_history(self) -> None:
        try:
            Path(self.history_path()).write_text(
                json.dumps(self.learning_history, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception:
            pass

    def append_history(self, event: str, model: str = "", version: int = 0, **values) -> None:
        record = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "machine": self.machine,
            "event": event,
            "model": model,
            "version": version,
        }
        record.update(values)
        self.learning_history.append(record)
        if len(self.learning_history) > HISTORY_LIMIT:
            self.learning_history = self.learning_history[-HISTORY_LIMIT:]
        self.save_history()

    def clear_history(self) -> None:
        self.learning_history = []
        self.save_history()

    # -- バックアップ ------------------------------------------------------
    def backup_models(self, out_path: str, selected_model: str = "") -> None:
        """モデル・学習データ・学習記録・機種設定をまとめてZIPにする。"""
        source = self.model_dir()
        with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for root, _dirs, files in os.walk(source):
                for name in files:
                    full = os.path.join(root, name)
                    arc = os.path.join("models", os.path.relpath(full, source)).replace("\\", "/")
                    zf.write(full, arc)
            if os.path.isfile(self.registry_path()):
                zf.write(self.registry_path(), REGISTRY_FILE)
            manifest = {
                "machine": self.machine,
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                "models": self.model_names(),
                "selected_model": selected_model,
            }
            zf.writestr("backup_manifest.json",
                        json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))

    def peek_backup(self, src: str) -> dict:
        """復元する前に、どの機種のバックアップかだけ読む。"""
        with zipfile.ZipFile(src, "r") as zf:
            return json.loads(zf.read("backup_manifest.json").decode("utf-8"))

    def restore_models(self, src: str) -> dict:
        """ZIPから models/ 以下を現在の機種のフォルダへ展開する。"""
        with zipfile.ZipFile(src, "r") as zf:
            manifest = json.loads(zf.read("backup_manifest.json").decode("utf-8"))
            target = self.model_dir()
            for member in zf.infolist():
                if not member.filename.startswith("models/") or member.is_dir():
                    continue
                rel = member.filename[len("models/"):]
                # ZIP内の "../" で外へ書き出されないようにする
                if ".." in Path(rel).parts:
                    continue
                dst = os.path.join(target, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with zf.open(member) as r, open(dst, "wb") as w:
                    shutil.copyfileobj(r, w)
        return manifest

    def backup_registry(self, out_path: str) -> None:
        if not os.path.isfile(self.registry_path()):
            self.save_settings()
        shutil.copy2(self.registry_path(), out_path)

    def restore_registry(self, src: str) -> None:
        data = json.loads(Path(src).read_text(encoding="utf-8-sig"))
        if not isinstance(data.get("machines"), list):
            raise ValueError("機種設定ファイルではありません。")
        shutil.copy2(src, self.registry_path())
        self.machine_names = list(data.get("machines", []))
        self.machine_folders = dict(data.get("folders", {}))
        self.feature_regions = dict(data.get("feature_regions", {}))
        self.convnext_model_map = dict(data.get("convnext_model_map", {}))
        self.side = self.normalize_side(self.ui.get("active_side", "A"))
