# -*- coding: utf-8 -*-
"""人工判定 -> AI Feedback 数据闭环。

Feedback 与 models 放在同一级目录：
    <训练工具目录>/
      models/
      feedback/
        <机种>/
          A/
            Images/OK|NG|GRAY/
            feedback_log.jsonl
            feedback_index.json

原则：
- 人工判定是最终标签。
- 每次人工点击 OK/NG/GRAY 都记录一次事件。
- 同一个 Sample 的训练快照只保留“最新人工标签”，避免旧标签残留。
- AI 信息（Group、4 View score/label、模型名）用于统计 FP/FN，不决定最终标签。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path


def _safe(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|]+', '_', str(text or '').strip()).strip(' ._') or 'unknown'


def _sample_id(sample: dict) -> str:
    value = str(sample.get('image_timestamp', '') or sample.get('timestamp', '')).strip()
    if value:
        return _safe(value)
    images = sample.get('images', {}) or {}
    for n in (1, 2, 3, 4):
        info = images.get(n)
        if isinstance(info, dict):
            stem = Path(str(info.get('filename', '') or info.get('path', ''))).stem
            if stem:
                stem = re.sub(r'_[1-4]$', '', stem)
                return _safe(stem)
    return f"sample_{int(time.time()*1000)}"


def feedback_kind(ai_label: str, human_label: str) -> str:
    ai = str(ai_label or '').upper()
    human = str(human_label or '').upper()
    if human == 'GRAY':
        return 'GRAY'
    if ai not in {'OK', 'NG', 'GRAY'}:
        return 'NO_AI'
    if ai == 'GRAY':
        return 'AI_GRAY'
    if ai == human:
        return 'CORRECT'
    if ai == 'NG' and human == 'OK':
        return 'FP'
    if ai == 'OK' and human == 'NG':
        return 'FN'
    return 'REVIEW'


class FeedbackStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def set_root(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def scope_dir(self, machine: str, side: str) -> Path:
        d = self.root / _safe(machine) / _safe(str(side).upper())
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _index_path(self, machine: str, side: str) -> Path:
        return self.scope_dir(machine, side) / 'feedback_index.json'

    def _log_path(self, machine: str, side: str) -> Path:
        return self.scope_dir(machine, side) / 'feedback_log.jsonl'

    def _load_index(self, machine: str, side: str) -> dict:
        p = self._index_path(machine, side)
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text(encoding='utf-8-sig'))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_index(self, machine: str, side: str, data: dict) -> None:
        self._index_path(machine, side).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8'
        )

    def record(self, *, sample: dict, human_label: str, ai_result: dict | None,
               machine: str, side: str, model_name: str = '', model_path: str = '') -> dict:
        human = str(human_label).upper()
        if human not in {'OK', 'NG', 'GRAY'}:
            raise ValueError(f'Unsupported human label: {human_label}')

        machine = str(machine or 'UNSET')
        side = str(side or 'A').upper()
        sid = _sample_id(sample)
        ai = dict(ai_result or {})
        ai_label = str(ai.get('label', '') or ai.get('group_label', '')).upper()
        kind = feedback_kind(ai_label, human)
        now = time.strftime('%Y-%m-%d %H:%M:%S')

        scope = self.scope_dir(machine, side)
        images_root = scope / 'Images'
        for label in ('OK', 'NG', 'GRAY'):
            (images_root / label).mkdir(parents=True, exist_ok=True)

        # 同一Sample只保留最新人工标签快照。
        prefix = f'FB_{sid}_'
        for label in ('OK', 'NG', 'GRAY'):
            for old in (images_root / label).glob(prefix + '*'):
                try:
                    old.unlink()
                except Exception:
                    pass

        saved_paths = []
        images = sample.get('images', {}) or {}
        target = images_root / human
        for view in (1, 2, 3, 4):
            info = images.get(view)
            src = str(info.get('path', '') if isinstance(info, dict) else '')
            if not src or not os.path.isfile(src):
                continue
            ext = Path(src).suffix.lower() or '.jpg'
            dst = target / f'FB_{sid}_{view}{ext}'
            shutil.copy2(src, dst)
            saved_paths.append(str(dst))

        record = {
            'sample_id': sid,
            'machine': machine,
            'side': side,
            'timestamp': now,
            'human_label': human,
            'ai_label': ai_label,
            'feedback_kind': kind,
            'model_name': str(model_name or ''),
            'model_path': str(model_path or ''),
            'ai_score': ai.get('score'),
            'threshold': ai.get('threshold'),
            'view_scores': list(ai.get('view_scores', []) or []),
            'view_labels': list(ai.get('view_labels', []) or []),
            'relative': list(ai.get('relative', []) or []),
            'suspect_index': ai.get('suspect_index'),
            'source_paths': [
                str((images.get(v) or {}).get('path', '')) if isinstance(images.get(v), dict) else ''
                for v in (1, 2, 3, 4)
            ],
            'feedback_paths': saved_paths,
        }

        with self._log_path(machine, side).open('a', encoding='utf-8') as f:
            f.write(json.dumps(record, ensure_ascii=False) + '\n')

        index = self._load_index(machine, side)
        index[sid] = record
        self._save_index(machine, side, index)
        return record

    def stats(self, machine: str, side: str) -> dict:
        rows = list(self._load_index(machine, side).values())
        out = {'TOTAL': len(rows), 'CORRECT': 0, 'FP': 0, 'FN': 0,
               'GRAY': 0, 'AI_GRAY': 0, 'NO_AI': 0, 'REVIEW': 0,
               'OK': 0, 'NG': 0}
        for r in rows:
            kind = str(r.get('feedback_kind', 'REVIEW'))
            out[kind] = out.get(kind, 0) + 1
            human = str(r.get('human_label', ''))
            if human in ('OK', 'NG'):
                out[human] += 1
        return out
