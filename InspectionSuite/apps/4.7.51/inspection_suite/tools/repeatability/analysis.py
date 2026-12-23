# -*- coding: utf-8 -*-
"""繰返し精度評価の計算部分（画面に一切依存しない）。

原版【模块02】から、判定・集計・状態保存のロジックだけを抜き出したもの。
数式や判定条件には手を入れていないので、出る数字は原版と一致する。

画面から切り離しておくと、
  ・単体で動かして数字を検算できる
  ・将来UIを差し替えても、この部分はそのまま使える
という利点がある。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from core.constants import (
    BACKUP_ROOT_FOLDER,
    COLOR_DEFAULT,
    COLOR_EX2,
    COLOR_GRAY,
    COLOR_MISMATCH,
    DEFAULT_BLOCK_SIZE,
    DEFAULT_MAX_ROWS,
    DEFAULT_RUN_COUNT,
    MANUAL_STATE_FILE,
    MAX_RUN_COUNT,
    SETTINGS_FILE,
)
from core.csv_utils import (
    apply_palette_block_reverse,
    is_aggregate_judgement_tool,
    parse_machine_records_from_csv,
)
from core.image_resolver import ImagePathResolver
from core.image_utils import judge_from_image_paths
from core.paths import data_path as app_path
from core.project_state import project_data_path, project_key, project_main_folder, validation_backup_root
from core.settings import load_json, save_json

__all__ = [
    "RunConfig", "AnalysisConfig", "ManualState",
    "is_mismatch", "is_exclusion2", "format_ng_tools",
    "analyze", "summarize", "status_tag", "status_color",
    "load_config", "save_config",
    "backup_root", "create_backup", "list_backups", "restore_backup",
]


# ---------------------------------------------------------------------------
# 設定
# ---------------------------------------------------------------------------
@dataclass
class RunConfig:
    """1回分の入力設定。"""

    csv: str = ""
    reverse: bool = False
    image_dir: str = ""          # V4.7 唯一の画像ソース
    report_image_dir: str = ""   # 旧設定・既存アルゴリズム互換のみ
    simulation_csv: str = ""

    def effective_report_dir(self) -> str:
        return self.image_dir.strip()


@dataclass
class AnalysisConfig:
    """ツール全体の入力設定。原版の各種 tk.StringVar をまとめたもの。"""

    run_count: int = DEFAULT_RUN_COUNT
    runs: list[RunConfig] = field(default_factory=lambda: [RunConfig() for _ in range(MAX_RUN_COUNT)])
    same_image_folder: bool = True
    target_accuracy: str = "90.00"
    machine_models: list[str] = field(default_factory=list)
    machine_model: str = ""
    inspection_side: str = "A端"
    block_size: str = str(DEFAULT_BLOCK_SIZE)
    max_rows: str = str(DEFAULT_MAX_ROWS)

    def normalized_run_count(self) -> int:
        try:
            n = int(self.run_count)
        except Exception:
            n = DEFAULT_RUN_COUNT
        return max(2, min(MAX_RUN_COUNT, n))

    def active_runs(self) -> list[RunConfig]:
        return self.runs[: self.normalized_run_count()]

    def sync_report_folders(self) -> None:
        for run in self.runs:
            run.report_image_dir = run.image_dir.strip()

    # -- JSON との相互変換（原版の設定ファイル形式をそのまま使う） -----------
    def to_payload(self) -> dict:
        return {
            "csv_paths": [r.csv.strip() for r in self.runs],
            "simulation_csv_paths": [r.simulation_csv.strip() for r in self.runs],
            "reverse_flags": [bool(r.reverse) for r in self.runs],
            "image_dirs": [r.image_dir.strip() for r in self.runs],
            "report_image_dirs": [r.image_dir.strip() for r in self.runs],  # legacy compatibility
            "same_image_folder": True,  # same source for image & report, not same run directory
            "target_accuracy": self.target_accuracy.strip(),
            "machine_models": list(self.machine_models),
            "machine_model": self.machine_model.strip(),
            "inspection_side": self.inspection_side,
            "block_size": self.block_size.strip(),
            "max_rows": self.max_rows.strip(),
            "run_count": self.normalized_run_count(),
        }

    @classmethod
    def from_payload(cls, data: dict) -> "AnalysisConfig":
        cfg = cls()
        if not isinstance(data, dict):
            return cfg

        csv_paths = data.get("csv_paths", [])
        simulation_paths = data.get("simulation_csv_paths", [])
        reverse_flags = data.get("reverse_flags", [])
        image_dirs = data.get("image_dirs", [])
        report_dirs = data.get("report_image_dirs", image_dirs)

        # Legacy project migration: when two sources differ, prefer the old
        # report original image path, falling back to an existing display path.
        # Both are preserved in compatibility keys on the next save.
        for i in range(MAX_RUN_COUNT):
            display = str(image_dirs[i]) if i < len(image_dirs) else ""
            report = str(report_dirs[i]) if i < len(report_dirs) else ""
            chosen = report if report and os.path.isdir(report) else (display or report)
            cfg.runs[i] = RunConfig(
                csv=str(csv_paths[i]) if i < len(csv_paths) else "",
                reverse=bool(reverse_flags[i]) if i < len(reverse_flags) else False,
                image_dir=chosen,
                report_image_dir=chosen,
                simulation_csv=str(simulation_paths[i]) if i < len(simulation_paths) else "",
            )

        cfg.same_image_folder = True
        cfg.target_accuracy = str(data.get("target_accuracy", "90.00"))
        cfg.machine_models = [str(x) for x in data.get("machine_models", []) if str(x).strip()]
        cfg.machine_model = str(data.get("machine_model", ""))
        cfg.inspection_side = str(data.get("inspection_side", "A端"))
        cfg.block_size = str(data.get("block_size", DEFAULT_BLOCK_SIZE))
        cfg.max_rows = str(data.get("max_rows", DEFAULT_MAX_ROWS))
        cfg.run_count = int(data.get("run_count", DEFAULT_RUN_COUNT) or DEFAULT_RUN_COUNT)

        cfg.sync_report_folders()
        return cfg


def load_config() -> AnalysisConfig:
    """原版と同じ repeatability2run_settings.json を読む。"""
    return AnalysisConfig.from_payload(load_json(SETTINGS_FILE, {}))


def save_config(config: AnalysisConfig) -> str | None:
    return save_json(SETTINGS_FILE, config.to_payload())


# ---------------------------------------------------------------------------
# GRAY などの手動設定の保存
# ---------------------------------------------------------------------------
class ManualState:
    """行ごとの手動GRAY設定と、画像を移動した先の記録。

    識別キーはCSVのタイムスタンプ列。画像を移動しても行を見失わない。
    （原版 _manual_state_key と同じ考え方）
    """

    def __init__(self) -> None:
        data = load_json(MANUAL_STATE_FILE, {"samples": {}})
        if not isinstance(data, dict):
            data = {"samples": {}}
        data.setdefault("samples", {})
        self.data = data

    @staticmethod
    def key_of(detail: dict) -> str:
        dates = [str(x).strip() for x in detail.get("dates", [])]
        return "|".join(dates)

    def save(self) -> str | None:
        return save_json(MANUAL_STATE_FILE, self.data)

    def replace(self, data: dict) -> None:
        if isinstance(data, dict):
            data.setdefault("samples", {})
            self.data = data
            self.save()

    def apply_to(self, details: list[dict]) -> None:
        """保存済みのGRAY設定と、移動後の画像パスを明細へ反映する。"""
        samples = self.data.get("samples", {})
        for d in details:
            saved = samples.get(self.key_of(d))
            if not saved:
                continue
            d["gray"] = bool(saved.get("gray", d.get("gray", False)))
            d["manual_match"] = False

            saved_paths = saved.get("current_paths", [])
            if saved_paths:
                # 画像番号1～4の位置を崩さない。欠損は空文字のまま保持する。
                rebuilt = [[x if x and os.path.isfile(x) else "" for x in run_paths] for run_paths in saved_paths]
                if any(any(run_paths) for run_paths in rebuilt):
                    d["images"] = rebuilt

            saved_report = saved.get("current_report_paths", [])
            if saved_report:
                rebuilt_report = [[x if x and os.path.isfile(x) else "" for x in run_paths] for run_paths in saved_report]
                if any(any(run_paths) for run_paths in rebuilt_report):
                    d["report_images"] = rebuilt_report

    # -- GRAYのON/OFFに合わせて実ファイルを移動する ------------------------
    @staticmethod
    def _unique_destination(path: str) -> str:
        if not os.path.exists(path):
            return path
        base, ext = os.path.splitext(path)
        index = 1
        while os.path.exists(f"{base}_{index:03d}{ext}"):
            index += 1
        return f"{base}_{index:03d}{ext}"

    def move_images(self, detail: dict, config: AnalysisConfig) -> list[str]:
        """表示画像とレポート原画像の両方を動かす。GRAY解除時は元の場所へ戻す。

        原版 _move_manual_images と同じ挙動。戻り値は失敗したファイルの説明。
        """
        key = self.key_of(detail)
        samples = self.data.setdefault("samples", {})
        state = samples.setdefault(key, {})
        state["gray"] = bool(detail.get("gray"))
        state["dates"] = list(detail.get("dates", []))
        target_name = "GRAY" if detail.get("gray") else None
        errors: list[str] = []

        def move_group(field_name: str, root_attr: str, origin_key: str, current_key: str) -> None:
            current = detail.get(field_name, [])
            origins = state.get(origin_key)
            if not origins:
                origins = [list(paths) for paths in current]
                state[origin_key] = origins

            new_sets = []
            for run_idx, paths in enumerate(current):
                if run_idx < len(config.runs):
                    run = config.runs[run_idx]
                    root = getattr(run, root_attr).strip()
                    if root_attr == "report_image_dir" and not root:
                        root = run.image_dir.strip()
                else:
                    root = ""

                origin_run = origins[run_idx] if run_idx < len(origins) else []
                new_paths = []
                for slot, src in enumerate(paths):
                    if not src:
                        continue
                    if target_name and root:
                        dest = os.path.join(root, target_name, os.path.basename(src))
                    else:
                        dest = origin_run[slot] if slot < len(origin_run) else src
                    try:
                        if os.path.abspath(src) == os.path.abspath(dest):
                            new_paths.append(src)
                            continue
                        if not os.path.isfile(src):
                            if os.path.isfile(dest):
                                new_paths.append(dest)
                            continue
                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        final_dest = dest if not os.path.exists(dest) else self._unique_destination(dest)
                        shutil.move(src, final_dest)
                        new_paths.append(final_dest)
                    except Exception as exc:
                        errors.append(f"{os.path.basename(src)}: {exc}")
                        new_paths.append(src)
                new_sets.append(new_paths)

            detail[field_name] = new_sets
            state[current_key] = [list(x) for x in new_sets]

        move_group("images", "image_dir", "original_paths", "current_paths")

        # 表示用とレポート用が同じフォルダなら、2回動かさず結果を流用する
        used = detail.get("images", [])
        same_sources = all(
            os.path.abspath(run.effective_report_dir()) == os.path.abspath(run.image_dir.strip())
            for run in config.runs[: len(used)]
            if run.image_dir.strip()
        )
        if same_sources:
            detail["report_images"] = [list(x) for x in used]
            state["current_report_paths"] = [list(x) for x in detail.get("report_images", [])]
        else:
            move_group("report_images", "report_image_dir", "original_report_paths", "current_report_paths")

        if not target_name and not errors:
            samples.pop(key, None)
        self.save()
        return errors


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------
def is_mismatch(judges) -> bool:
    if any(j not in ("OK", "NG") for j in judges):
        return True
    return not (all(j == "OK" for j in judges) or all(j == "NG" for j in judges))


def is_exclusion2(machine_judges) -> bool:
    """②途中付着異物・ブレ：1回目OK → 途中NG → 最後までOKに戻らない。"""
    if not machine_judges:
        return False
    if machine_judges[0] != "OK":
        return False
    seen_ng = False
    for j in machine_judges[1:]:
        if j == "NG":
            seen_ng = True
        elif j == "OK" and seen_ng:
            return False
    return seen_ng


def format_ng_tools(machine_judges, ng_tools_per_run) -> str:
    """不一致行について、各回のNGツール名を「n回目:ツールA,ツールB」でまとめる。"""
    parts = []
    for i, (judge, tools) in enumerate(zip(machine_judges, ng_tools_per_run), start=1):
        visible = [x for x in tools if not is_aggregate_judgement_tool(x)]
        if judge == "NG" and visible:
            parts.append(f"{i}回目:{','.join(visible)}")
    return " / ".join(parts)


def status_tag(detail: dict) -> str:
    if detail["ex2"]:
        return "ex2"
    if detail["gray"]:
        return "gray"
    if detail["mismatch"]:
        return "mismatch"
    return "ok"


def status_color(detail: dict) -> str:
    return {
        "ex2": COLOR_EX2,
        "gray": COLOR_GRAY,
        "mismatch": COLOR_MISMATCH,
        "ok": COLOR_DEFAULT,
    }[status_tag(detail)]


# ---------------------------------------------------------------------------
# 集計本体
# ---------------------------------------------------------------------------
class AnalysisError(Exception):
    pass


def analyze(config: AnalysisConfig, report=None, on_batch=None) -> tuple[list[dict], list[int]]:
    """CSVと画像フォルダを突き合わせて明細を作る。

    report は進捗テキストを受け取る関数（バックグラウンド実行用）。
    on_batch は完成した明細を小分けにして受け取る関数（画面の逐次更新用）。
    戻り値は (明細リスト, 各回のCSV有効行数)。
    """
    def say(text: str) -> None:
        if report is not None:
            report(text)

    n = config.normalized_run_count()
    try:
        block_size = int(config.block_size.strip())
        max_rows = int(config.max_rows.strip())
    except Exception:
        block_size, max_rows = DEFAULT_BLOCK_SIZE, DEFAULT_MAX_ROWS

    run_data = []
    lengths = []
    for run_idx, run in enumerate(config.active_runs(), start=1):
        say(f"CSV読み込み {run_idx}/{n}")
        records = parse_machine_records_from_csv(run.csv.strip())
        if run.simulation_csv.strip():
            simulated = parse_machine_records_from_csv(run.simulation_csv.strip())
            if not records or len(simulated) != len(records):
                raise AnalysisError(
                    f"{run_idx}回目：元CSVと再シミュレーションCSVの有効行数が一致しません"
                    f"（元CSV: {len(records)} / 再シミュレーション: {len(simulated)}）。"
                )
            # Simulation results follow the original sample order; original
            # timestamps anchor image lookup and manual state.
            records = [
                dict(result, date=original["date"], image_key=original["image_key"])
                for original, result in zip(records, simulated)
            ]
        if run.reverse:
            records = apply_palette_block_reverse(records, block_size=block_size, max_rows=max_rows)

        # CSVですでに15桁 image_key が分かっているため、画像フォルダ全体は走査しない。
        # 必要な <key>_1～_4 だけを直接解決し、キー単位でキャッシュする。
        say(f"画像パス準備 {run_idx}/{n}")
        image_root = run.image_dir.strip()
        report_root = run.effective_report_dir()
        image_resolver = ImagePathResolver(image_root)
        if image_root and report_root and os.path.abspath(report_root) == os.path.abspath(image_root):
            report_resolver = image_resolver
        else:
            report_resolver = ImagePathResolver(report_root)

        run_data.append({
            "records": records,
            "image_resolver": image_resolver,
            "report_image_resolver": report_resolver,
        })
        lengths.append(len(records))

    if not lengths or min(lengths) == 0:
        raise AnalysisError("有効なCSV判定データがありません。")

    total = min(lengths)
    say(f"突き合わせ中 0/{total}")

    details: list[dict] = []
    pending_details: list[dict] = []
    last_batch_report = time.monotonic()
    for idx in range(total):
        if idx % 200 == 0:
            say(f"突き合わせ中 {idx}/{total}")

        machine_judges = []
        image_sets = []
        report_image_sets = []
        row_dates = []
        ng_tools_per_run = []
        ng_tools_by_image_per_run = []
        common_ng_tools_per_run = []
        any_gray_in_folder = False

        for r in range(n):
            rec = run_data[r]["records"][idx]
            machine_judges.append(rec["judge"])
            row_dates.append(rec["date"])
            ng_tools_per_run.append(rec.get("ng_tools", []))
            ng_tools_by_image_per_run.append(rec.get("ng_tools_by_image", {1: [], 2: [], 3: [], 4: []}))
            common_ng_tools_per_run.append([])

            key = rec["image_key"]
            resolved = run_data[r]["image_resolver"].resolve(key) if key else None
            paths = list(resolved.paths) if resolved is not None else ["", "", "", ""]
            image_sets.append(paths)

            report_resolved = run_data[r]["report_image_resolver"].resolve(key) if key else None
            report_paths = list(report_resolved.paths) if report_resolved is not None else ["", "", "", ""]
            report_image_sets.append(report_paths if any(report_paths) else list(paths))
            if judge_from_image_paths(paths) == "GRAY":
                any_gray_in_folder = True

        mismatch = is_mismatch(machine_judges)
        # GRAYは「人が最終判断するもの」。現在GRAYフォルダにある画像は自動でGRAY扱いにし、
        # CSVの自動判定（OK/NG）の対象から外す。（原版と同じ方針）
        gray = any_gray_in_folder
        ex2 = is_exclusion2(machine_judges)

        detail = {
            "no": idx + 1,
            "machine": machine_judges,
            "dates": row_dates,
            "mismatch": mismatch,
            "gray": gray,
            "ex2": ex2,
            "manual_match": False,
            "images": image_sets,
            "report_images": report_image_sets,
            "ng_tools": ng_tools_per_run,
            "ng_tools_by_image": ng_tools_by_image_per_run,
            "common_ng_tools": common_ng_tools_per_run,
            "ng_tools_text": format_ng_tools(machine_judges, ng_tools_per_run) if mismatch else "",
        }
        details.append(detail)
        pending_details.append(detail)

        # GUIへの通知を適度にまとめ、Qtのイベントキューと表の更新が詰まらないようにする。
        now = time.monotonic()
        if on_batch is not None and (
            len(pending_details) >= 100 or now - last_batch_report >= 0.2
        ):
            on_batch(pending_details, idx + 1, total)
            pending_details = []
            last_batch_report = now

    if on_batch is not None and pending_details:
        on_batch(pending_details, total, total)

    say("集計中...")
    return details, lengths


def summarize(details: list[dict]) -> dict:
    """原版 _recompute_summary_from_details と同じ計算。"""
    total = len(details)
    mismatch_count = sum(1 for d in details if d["mismatch"])
    gray_count = sum(1 for d in details if d["gray"])
    ex2_count = sum(1 for d in details if d["ex2"])

    effective_total = 0
    effective_mismatch = 0
    for d in details:
        if d["gray"] or d["ex2"]:
            continue
        effective_total += 1
        if d["mismatch"]:
            effective_mismatch += 1

    accuracy = ((total - mismatch_count) / total * 100.0) if total else 0.0
    effective_accuracy = (
        (effective_total - effective_mismatch) / effective_total * 100.0
    ) if effective_total else 0.0

    return {
        "total": total,
        "mismatch": mismatch_count,
        "accuracy": accuracy,
        "gray": gray_count,
        "ex2": ex2_count,
        "effective_total": effective_total,
        "effective_mismatch": effective_mismatch,
        "effective_accuracy": effective_accuracy,
    }


# ---------------------------------------------------------------------------
# 設定バックアップ
# ---------------------------------------------------------------------------
def project_key_for_config(config: AnalysisConfig) -> str:
    return project_key(
        value
        for run in config.active_runs()
        for value in (run.csv, run.image_dir)
    )


def backup_root(config: AnalysisConfig | None = None, main_folder: str = "") -> str:
    if not main_folder and config is not None:
        main_folder = project_main_folder(
            value for run in config.active_runs() for value in (run.csv, run.image_dir)
        )
    return validation_backup_root(main_folder, "Repeatability") if main_folder else ""


def create_backup(config: AnalysisConfig, main_folder: str = "") -> str:
    """日時つきフォルダを1つ作り、選択内容とGRAY状態のコピーを保存する。

    元のCSVや画像本体はコピーしない（原版と同じ）。
    """
    save_config(config)
    root = backup_root(config, main_folder)
    if not root:
        raise ValueError("検証の主フォルダーを特定できません。バックアップ先を指定してください。")
    os.makedirs(root, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    # 実ファイル名は短い ASCII 名に固定する。表示情報は JSON 内に保持する。
    # ZIP 展開時の Unicode エスケープ膨張と Windows の長いパス問題を避ける。
    folder = os.path.join(root, stamp)
    suffix = 1
    while os.path.exists(folder):
        folder = os.path.join(root, f"{stamp}_{suffix:02d}")
        suffix += 1
    os.makedirs(folder, exist_ok=False)

    payload = config.to_payload()
    payload["backup_created_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(os.path.join(folder, "selection.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    for src_name in (SETTINGS_FILE, MANUAL_STATE_FILE):
        src = app_path(src_name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(folder, src_name))

    readme = [
        "繰返し精度評価 作業状態保存",
        "",
        f"作成日時: {time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"機種: {config.machine_model.strip() or '未設定'}",
        f"検査端: {config.inspection_side}",
        f"回数: {config.normalized_run_count()}回",
        "",
        "このフォルダには、CSV・画像フォルダの選択パスと、",
        "反転設定、機種、検査端、目標一致率、GRAY判定状態のコピーが保存されています。",
        "元のCSVや画像本体はコピーしません。",
    ]
    Path(os.path.join(folder, "readme.txt")).write_text("\n".join(readme), encoding="utf-8")
    return folder


def list_backups(config: AnalysisConfig | None = None, main_folder: str = "") -> list[tuple[float, str, str, str]]:
    """(更新時刻, フォルダ名, フルパス, 設定JSONのパス) を新しい順で返す。"""
    root = backup_root(config, main_folder) if config else ""
    roots = [root] if root else []
    # V4.7.19 app-data backups remain visible for migration/restore.
    prior_root = project_data_path(project_key_for_config(config), BACKUP_ROOT_FOLDER) if config else ""
    if prior_root and os.path.isdir(prior_root) and os.path.normcase(prior_root) not in {os.path.normcase(x) for x in roots}:
        roots.append(prior_root)
    # Keep older global backups available after moving to project-scoped storage.
    legacy_root = app_path(BACKUP_ROOT_FOLDER)
    if os.path.isdir(legacy_root) and os.path.normcase(legacy_root) not in {os.path.normcase(x) for x in roots}:
        roots.append(legacy_root)
    result = []
    for current_root in roots:
        for name in os.listdir(current_root):
            folder = os.path.join(current_root, name)
            config_path = os.path.join(folder, "selection.json")
            if not os.path.isfile(config_path):
                legacy_path = os.path.join(folder, "現在の選択フォルダ.json")
                if os.path.isfile(legacy_path):
                    config_path = legacy_path
            if os.path.isdir(folder) and os.path.isfile(config_path):
                try:
                    mtime = os.path.getmtime(config_path)
                except Exception:
                    mtime = 0.0
                result.append((mtime, name, folder, config_path))
    result.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return result


def restore_backup(folder: str, manual_state: ManualState) -> AnalysisConfig:
    """バックアップフォルダから設定とGRAY状態を復元する。"""
    config_path = os.path.join(folder, "selection.json")
    if not os.path.isfile(config_path):
        legacy_path = os.path.join(folder, "現在の選択フォルダ.json")
        if os.path.isfile(legacy_path):
            config_path = legacy_path
        else:
            raise FileNotFoundError("selection.json が見つかりません。")

    with open(config_path, "r", encoding="utf-8-sig") as f:
        data = json.load(f)
    config = AnalysisConfig.from_payload(data)
    save_config(config)

    state_path = os.path.join(folder, MANUAL_STATE_FILE)
    if os.path.isfile(state_path):
        with open(state_path, "r", encoding="utf-8-sig") as f:
            state = json.load(f)
        if isinstance(state, dict):
            manual_state.replace(state)

    return config
