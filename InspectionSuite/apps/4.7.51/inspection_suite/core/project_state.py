# -*- coding: utf-8 -*-
"""Project-scoped state storage that stays outside user source data folders."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from .paths import data_path


def project_key(paths) -> str:
    """Return a stable project identity from its selected input paths.

    The canonical input paths distinguish projects while keeping state in the
    application's data area; no files are created beside source CSV/images.
    """
    values = []
    for value in paths or ():
        text = str(value or "").strip()
        if not text:
            continue
        try:
            text = os.path.normcase(os.path.realpath(os.path.expanduser(text)))
        except Exception:
            text = os.path.normcase(text)
        values.append(text)
    values = sorted(set(values))
    if not values:
        return "default"
    digest = hashlib.sha256(json.dumps(values, ensure_ascii=True).encode("utf-8")).hexdigest()[:24]
    return digest


def project_data_path(project: str, *parts: str) -> str:
    safe = "".join(ch for ch in str(project or "default") if ch.isalnum() or ch in "-_") or "default"
    return data_path("projects", safe, *parts)


def project_main_folder(paths) -> str:
    """Infer a validation project's main folder from its selected inputs."""
    folders = []
    for value in paths or ():
        text = str(value or "").strip()
        if not text:
            continue
        path = Path(os.path.expanduser(text)).resolve()
        # CSVs and other file inputs belong to the folder that contains them.
        if not path.is_dir() and (path.suffix or path.is_file()):
            path = path.parent
        folders.append(os.path.normcase(str(path)))
    folders = list(dict.fromkeys(folders))
    if not folders:
        return ""
    try:
        common = Path(os.path.commonpath(folders))
    except (ValueError, OSError):
        return folders[0]
    # Never put application backups in a drive root or the user's home root
    # when unrelated datasets happen to share that ancestor.
    roots = {os.path.normcase(str(Path(p.anchor))) for p in folders}
    broad = {os.path.normcase(str(common)), os.path.normcase(str(Path.home().resolve()))}
    if broad.intersection(roots) or os.path.normcase(str(common)) == os.path.normcase(str(Path.home().resolve())):
        return folders[0]
    return str(common)


def validation_backup_root(main_folder: str, tool: str) -> str:
    safe = "".join(ch for ch in str(tool or "validation") if ch.isalnum() or ch in "-_") or "validation"
    return str(Path(main_folder) / "InspectionSuite_Backups" / safe)

