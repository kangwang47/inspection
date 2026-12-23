# -*- coding: utf-8 -*-
"""画像仕分け用共享 ConvNeXt AI 辅助。

实际模型定义/预处理/AND判定逻辑全部复用 classification_ai.convnext_runtime，
避免训练、AI主页面、纯人工页面出现三套不同模型解释。
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal

from tools.classification_ai.convnext_runtime import ConvNeXtRuntime


class AiAssistEngine(QObject):
    loaded = Signal(str, float, str)
    failed = Signal(str)
    result = Signal(int, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.runtime = ConvNeXtRuntime(self)
        self.runtime.loaded.connect(self._loaded)
        self.runtime.failed.connect(self.failed.emit)

    @property
    def ready(self) -> bool:
        return self.runtime.ready

    @property
    def threshold(self) -> float:
        return self.runtime.saved_threshold

    @property
    def metadata(self) -> dict:
        return dict(getattr(self.runtime, "metadata", {}) or {})

    def load_async(self, path: str) -> None:
        self.runtime.load_async(path)

    def _loaded(self, path: str, threshold: float, device: str, _meta) -> None:
        self.loaded.emit(path, threshold, device)

    def infer_async(self, paths: list[str], token: int) -> None:
        if not self.runtime.ready:
            return

        def worker():
            try:
                result = self.runtime.predict(
                    paths,
                    threshold=self.runtime.saved_threshold,
                    gray_margin=0.0,
                    explain_views=True,
                    localize_defects=False,
                )
                # 保持旧manual.py期望字段，同时带上新版逐图字段。
                result["is_ng"] = (result.get("label") == "NG")
                self.result.emit(token, result)
            except Exception as exc:
                self.result.emit(token, {
                    "error": f"{type(exc).__name__}: {exc}"
                })

        threading.Thread(target=worker, daemon=True).start()
