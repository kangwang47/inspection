# -*- coding: utf-8 -*-
"""CSV工具性能分析の計算部分（画面に一切依存しない）。

原版【模块03】の解析・統計・異常値検出をそのまま移植したもの。
数式には手を入れていないので、出る数字は原版と一致する。

性能について
------------
原版のコメントにあるとおり、各行のセルは行ごとに1回だけ strip し、
以降は使い回す。以前は _is_numeric_token / _parse_r_block の中でも
同じセルを何度も strip しており、463行・約2500列のCSVで str.strip() が
160万回以上呼ばれ、解析だけで約2秒かかっていた。この方針は維持する。
"""

from __future__ import annotations

import csv
import math
import re

from core.constants import DATE_TEXT_RE
from core.csv_utils import normalize_machine_judge

__all__ = [
    "parse_tool_metric_records", "group_by_tool_metric",
    "filter_series", "compute_stats", "detect_outliers",
    "compute_tool_time_ranking", "compute_performance_overview", "parse_tool_judgements", "summarize_tool_judgements",
    "parse_tool_judgement_format",
    "STAT_ROWS",
]

NUMERIC_TOKEN_RE = re.compile(r"^[+-]?\d+\.?\d*(?:[eE][+-]?\d+)?$")

# 統計表に出す行。(内部キー, 表示ラベル)
STAT_ROWS = [
    ("N", "N"), ("Mean", "Mean"), ("Median", "Median"), ("SD", "SD"),
    ("CV", "CV (%)"), ("Min", "Min"), ("Max", "Max"), ("Range", "Range"),
    ("P1", "P1"), ("P5", "P5"), ("P10", "P10"), ("P25", "P25"),
    ("P50", "P50"), ("P75", "P75"), ("P90", "P90"), ("P95", "P95"), ("P99", "P99"),
]


def _is_numeric_token(s: str) -> bool:
    """数値トークンかどうか。呼び出し側で strip 済みの文字列を渡す契約。"""
    if not s:
        return False
    return bool(NUMERIC_TOKEN_RE.fullmatch(s))


def _parse_r_block(cells, start: int, end: int):
    """cells[start] == 'R' を先頭とする1ブロックを解析する。

    戻り値: (r_number, tool_name, block_judge, metrics)
    metrics は (metric_name, occurrence, value) のリスト。
    occurrence は「同じラベルが同一ブロック内で何回目に出現したか」。
    """
    n = len(cells)
    r_number = cells[start + 1] if start + 1 < min(end, n) else ""
    tool_name = cells[start + 4] if start + 4 < min(end, n) else ""

    judge = ""
    metrics = []
    occurrence_counter: dict[str, int] = {}

    k = start + 5
    while k < end:
        tok = cells[k] if k < n else ""
        if not tok:
            k += 1
            continue
        if tok in ("OK", "NG") and not judge:
            judge = tok
            k += 1
            continue
        if _is_numeric_token(tok):
            # ラベルの無い孤立した数値（想定外の構造）は無視する
            k += 1
            continue

        # ラベルとみなし、後続の空白セルをスキップして数値を探す
        label = tok
        m = k + 1
        while m < end and not (cells[m] if m < n else ""):
            m += 1
        if m < end and m < n and _is_numeric_token(cells[m]):
            occurrence_counter[label] = occurrence_counter.get(label, 0) + 1
            try:
                value = float(cells[m])
            except ValueError:
                value = None
            if value is not None:
                metrics.append((label, occurrence_counter[label], value))
            k = m + 1
        else:
            k += 1

    return r_number, tool_name, judge, metrics


def parse_tool_metric_records(path: str, report=None) -> list[dict]:
    """CSVを (ツール, メトリクス, 出現回数, 値) のフラットなレコード列にする。"""
    records = []
    product_index = 1

    with open(path, "r", encoding="cp932", errors="replace", newline="") as f:
        reader = csv.reader(f)
        for csv_row, row in enumerate(reader,start=1):
            if report is not None and csv_row % 100 == 0:
                report(f"解析中... {csv_row}行")

            stripped_row = [c.strip() for c in row]

            date_idx = None
            date_text = ""
            for i, cell in enumerate(stripped_row):
                if DATE_TEXT_RE.match(cell):
                    date_idx = i
                    date_text = cell
                    break
            if date_idx is None:
                continue

            overall_judge = ""
            if date_idx + 3 < len(stripped_row):
                overall_judge = normalize_machine_judge(stripped_row[date_idx + 3])

            n = len(stripped_row)
            i = 0
            while i < n:
                if stripped_row[i] == "R":
                    j = i + 1
                    while j < n and stripped_row[j] != "R":
                        j += 1
                    r_number, tool_name, block_judge, metrics = _parse_r_block(stripped_row, i, j)
                    for metric_name, occurrence, value in metrics:
                        records.append({
                            "product_index": product_index,
                            "csv_row": csv_row,
                            "date": date_text,
                            "overall_judge": overall_judge,
                            "r_number": r_number,
                            "tool_name": tool_name,
                            "block_judge": block_judge,
                            "metric_name": metric_name,
                            "metric_occurrence": occurrence,
                            "value": value,
                        })
                    i = j
                else:
                    i += 1

            product_index += 1

    return records


def parse_tool_judgements(path: str, report=None) -> tuple[list[dict], int]:
    """各RブロックにOK/NG判定が出たかを集計するための軽量データを読む。

    数値メトリクスの有無は問わない。判定トークンが無いRブロックは「未判定」として
    記録しないため、天梯図では空白になる。
    """
    judged = []
    product_index = 1
    with open(path, "r", encoding="cp932", errors="replace", newline="") as f:
        reader = csv.reader(f)
        for csv_row, row in enumerate(reader, start=1):
            if report is not None and csv_row % 100 == 0:
                report(f"判定マップ解析中... {csv_row}行")
            cells = [c.strip() for c in row]
            date_text = next((c for c in cells if DATE_TEXT_RE.match(c)), "")
            n = len(cells)
            index = 0
            while index < n:
                if cells[index] != "R":
                    index += 1
                    continue
                end = index + 1
                while end < n and cells[end] != "R":
                    end += 1
                r_number, tool_name, block_judge, _metrics = _parse_r_block(cells, index, end)
                if tool_name and block_judge in ("OK", "NG"):
                    judged.append({
                        "product_index": product_index,
                        "csv_row": csv_row,
                        "date": date_text,
                        "r_number": r_number,
                        "tool_name": tool_name,
                        "judge": block_judge,
                    })
                index = end
            product_index += 1
    return judged, max(0, product_index - 1)


def parse_tool_judgement_format(path: str) -> list[dict]:
    """CSVの代表1行だけから、各R工具ブロックにOK/NGがあるかを調べる。

    これは製品ごとの判定率ではなく、CSVフォーマットの存在確認用。
    戻り値の ``level`` は判定あり=1、判定なし=0。
    """
    with open(path, "r", encoding="cp932", errors="replace", newline="") as f:
        reader = csv.reader(f)
        for row in reader:
            cells = [c.strip() for c in row]
            if not any(DATE_TEXT_RE.match(c) for c in cells):
                continue
            result = []
            seen_tools = set()
            index = 0
            while index < len(cells):
                if cells[index] != "R":
                    index += 1
                    continue
                end = index + 1
                while end < len(cells) and cells[end] != "R":
                    end += 1
                r_number, tool_name, block_judge, _metrics = _parse_r_block(cells, index, end)
                # 同じ工具が複数のRに出ていても、最初の1件だけを表示する。
                if tool_name and tool_name not in seen_tools:
                    seen_tools.add(tool_name)
                    result.append({
                        "order": 0,
                        "r_number": r_number,
                        "tool_name": tool_name,
                        "judge": block_judge if block_judge in ("OK", "NG") else "",
                        "level": 1 if block_judge in ("OK", "NG") else 0,
                    })
                index = end
            # R番号では並べ替えず、CSV内で最初に現れた順序を保つ。
            for order, item in enumerate(result, start=1):
                item["order"] = order
            return result
    return []


def summarize_tool_judgements(judged, product_count: int) -> list[dict]:
    """工具ごとの製品別判定マップを作る。NGはOKより優先する。"""
    by_tool: dict[str, dict[int, str]] = {}
    for row in judged:
        tool = str(row.get("tool_name", "")).strip()
        product = int(row.get("product_index", 0))
        judge = str(row.get("judge", ""))
        if not tool or product < 1 or judge not in ("OK", "NG"):
            continue
        existing = by_tool.setdefault(tool, {}).get(product)
        by_tool[tool][product] = "NG" if judge == "NG" or existing == "NG" else "OK"

    result = []
    total = max(0, int(product_count))
    for tool in sorted(by_tool):
        states = by_tool[tool]
        ok = sum(value == "OK" for value in states.values())
        ng = sum(value == "NG" for value in states.values())
        result.append({
            "tool_name": tool,
            "states": states,
            "OK": ok,
            "NG": ng,
            "Judged": ok + ng,
            "Total": total,
            "Rate": ((ok + ng) / total * 100.0) if total else 0.0,
        })
    return result


def group_by_tool_metric(records) -> dict:
    """(ツール名, メトリクス名) -> レコード一覧 にまとめる。"""
    grouped: dict[tuple[str, str], list] = {}
    for r in records:
        grouped.setdefault((r["tool_name"], r["metric_name"]), []).append(r)
    return grouped


def _time_records(records, judge_filter: str = ""):
    """Timeメトリクスだけを有限値で返す。性能分析の共通入口。"""
    result = []
    for record in records:
        if str(record.get("metric_name", "")).strip().casefold() != "time":
            continue
        if judge_filter and record.get("overall_judge") != judge_filter:
            continue
        tool_name = str(record.get("tool_name", "")).strip()
        value = record.get("value")
        if not tool_name or value is None or not math.isfinite(value):
            continue
        result.append(record)
    return result


def compute_tool_time_ranking(records, judge_filter: str = "") -> list[dict]:
    """工具ごとのTime性能を返す。平均だけでなく総時間・占有率・P95・CVも計算する。"""
    grouped: dict[str, list[float]] = {}
    time_records = _time_records(records, judge_filter)
    for record in time_records:
        grouped.setdefault(str(record["tool_name"]).strip(), []).append(float(record["value"]))

    grand_total = sum(sum(values) for values in grouped.values())
    ranking = []
    for tool_name, values in grouped.items():
        stats = compute_stats(values)
        total = float(sum(values))
        ranking.append({
            "tool_name": tool_name, "N": stats["N"], "Mean": stats["Mean"],
            "Median": stats["Median"], "SD": stats["SD"], "CV": stats["CV"],
            "Min": stats["Min"], "Max": stats["Max"], "P95": stats["P95"],
            "Total": total, "Share": (total / grand_total * 100.0) if grand_total else 0.0,
        })

    # 性能改善の優先度が分かるよう、既定は総時間占有率（総時間）順。
    ranking.sort(key=lambda row: (-row["Total"], -row["Mean"], row["tool_name"]))
    for rank, row in enumerate(ranking, start=1):
        row["Rank"] = rank
    return ranking


def compute_performance_overview(records, judge_filter: str = "") -> dict:
    """1 CSVの性能概要。SampleごとのTime合計と工具別ボトルネックを一度に作る。"""
    time_records = _time_records(records, judge_filter)
    by_product: dict[int, float] = {}
    product_judge: dict[int, str] = {}
    for record in time_records:
        pi = int(record.get("product_index", 0) or 0)
        if pi < 1:
            continue
        by_product[pi] = by_product.get(pi, 0.0) + float(record["value"])
        product_judge[pi] = str(record.get("overall_judge", ""))

    product_indices = sorted(by_product)
    totals = [by_product[i] for i in product_indices]
    stats = compute_stats(totals) if totals else {}
    ranking = compute_tool_time_ranking(records, judge_filter)
    slowest = max(zip(product_indices, totals), key=lambda x: x[1]) if totals else (0, 0.0)

    ok_values = [by_product[i] for i in product_indices if product_judge.get(i) == "OK"]
    ng_values = [by_product[i] for i in product_indices if product_judge.get(i) == "NG"]
    ok_mean = (sum(ok_values) / len(ok_values)) if ok_values else None
    ng_mean = (sum(ng_values) / len(ng_values)) if ng_values else None

    return {
        "product_indices": product_indices, "totals": totals, "stats": stats,
        "ranking": ranking, "slowest_product": slowest[0], "slowest_time": slowest[1],
        "tool_count": len(ranking), "time_record_count": len(time_records),
        "ok_mean": ok_mean, "ng_mean": ng_mean,
    }


def filter_series(recs, judge_filter: str = "", occurrence_filter: str = ""):
    """判定・出現回数で絞り、(product_indices, values, 除外件数) を返す。

    値が inf/-inf/NaN のもの（測定器のエラーコード「+9.99999e+999」等が
    float変換でオーバーフローしたもの）は統計・グラフが破綻するため除外し、
    除外件数も返して呼び出し側で知らせられるようにする（原版と同じ）。

    judge_filter / occurrence_filter は空文字なら「すべて」の意味。
    """
    filtered = []
    for r in recs:
        if judge_filter and r["overall_judge"] != judge_filter:
            continue
        if occurrence_filter and str(r["metric_occurrence"]) != occurrence_filter:
            continue
        filtered.append(r)

    filtered.sort(key=lambda r: r["product_index"])

    product_indices = []
    values = []
    excluded = 0
    for r in filtered:
        v = r["value"]
        if v is None or not math.isfinite(v):
            excluded += 1
            continue
        product_indices.append(r["product_index"])
        values.append(v)
    return product_indices, values, excluded


def compute_stats(values) -> dict:
    """原版 _compute_stats と同一。numpy を使う。"""
    from core import lazy

    lazy.ensure_numpy()
    np = lazy.np

    arr = np.array(values, dtype=float)
    n = len(arr)
    mean = float(np.mean(arr))
    sd = float(np.std(arr, ddof=1)) if n > 1 else 0.0
    stats = {
        "N": n,
        "Mean": mean,
        "Median": float(np.median(arr)),
        "SD": sd,
        "CV": (sd / mean * 100.0) if mean else 0.0,
        "Min": float(np.min(arr)),
        "Max": float(np.max(arr)),
    }
    stats["Range"] = stats["Max"] - stats["Min"]
    for p in (1, 5, 10, 25, 50, 75, 90, 95, 99):
        stats[f"P{p}"] = float(np.percentile(arr, p))

    # σ表示用。1行で「μ±nσ」の上下限を出せるように5σまで保持する。
    # SD は標本標準偏差（ddof=1）なので、異常値判定のσと同じ定義。
    for sigma_n in range(1, 6):
        delta = sigma_n * sd
        stats[f"Sigma{sigma_n}"] = delta
        stats[f"Sigma{sigma_n}Low"] = mean - delta
        stats[f"Sigma{sigma_n}High"] = mean + delta
    return stats


def detect_outliers(product_indices, values, method: str, recs):
    """異常値を検出する。method は "なし" / "1σ".."5σ" / それ以外はIQR。

    戻り値: [(product_index, 値, CSV行, R番号), ...]（原版と同じ）
    """
    if method == "なし" or len(values) < 2:
        return []

    from core import lazy

    lazy.ensure_numpy()
    np = lazy.np

    arr = np.array(values, dtype=float)
    sigma_match = re.fullmatch(r"([1-5])σ", str(method))
    if sigma_match:
        sigma_n = int(sigma_match.group(1))
        mean = np.mean(arr)
        sd = np.std(arr, ddof=1)
        lo, hi = mean - sigma_n * sd, mean + sigma_n * sd
    else:  # IQR
        q1, q3 = np.percentile(arr, 25), np.percentile(arr, 75)
        iqr = q3 - q1
        lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr

    recs_by_pi: dict[int, list] = {}
    for r in recs:
        recs_by_pi.setdefault(r["product_index"], []).append(r)

    result = []
    for pi, v in zip(product_indices, values):
        if v < lo or v > hi:
            csv_row = ""
            r_number = ""
            for r in recs_by_pi.get(pi, []):
                if r["value"] is not None and abs(r["value"] - v) < 1e-12:
                    csv_row = r["csv_row"]
                    r_number = r["r_number"]
                    break
            result.append((pi, v, csv_row, r_number))
    return result
