# -*- coding: utf-8 -*-
"""検査機CSVの読み取りと解析。原版【模块00】からロジックをそのまま移植。

判定ロジックには一切手を入れていない。出力される数値は原版と同じになる。
"""

from __future__ import annotations

import csv
import codecs
from collections import Counter
from pathlib import Path

from .constants import (
    CSV_ENCODING_CANDIDATES,
    DATE_TEXT_RE,
    DEFAULT_BLOCK_SIZE,
    DEFAULT_MAX_ROWS,
)

__all__ = [
    "normalize_machine_judge", "date_text_to_image_key",
    "is_aggregate_judgement_tool", "extract_ng_tool_details", "extract_ng_tool_names",
    "parse_machine_records_from_csv", "apply_palette_block_reverse",
    "detect_encoding", "detect_dialect", "read_csv_rows",
]

import re


def normalize_machine_judge(value: str) -> str:
    if str(value).strip().upper() == "NG":
        return "NG"
    return "OK"


def date_text_to_image_key(date_text: str) -> str:
    """CSVの日時テキストを、画像ファイル名に含まれる15桁キーへ変換する。"""
    m = re.match(r"(\d{4})/(\d{2})/(\d{2}) (\d{2}):(\d{2}):(\d{2}):(\d{3})", str(date_text).strip())
    if not m:
        return ""
    yyyy, mm, dd, hh, mi, ss, ms = m.groups()
    return f"{yyyy[2:]}{mm}{dd}{hh}{mi}{ss}{ms}"


def is_aggregate_judgement_tool(name) -> bool:
    """処理結果出力演算などのAND/OR総合判定を、実工具の統計から除外する。"""
    text = str(name or "").strip()
    return bool(text) and (
        text.startswith("処理結果出力演算_")
        or ("処理結果出力演算" in text and "総合判定" in text)
    )


def _tool_block_judge(block: list[str]) -> str:
    """Rブロック内の明示OK/NGを工具判定として返す。"""
    vals = [str(v).strip() for v in block]

    # 旧形式：工具名の後ろ
    for value in vals[5:]:
        judge = value.upper()
        if judge in ("OK", "NG"):
            return judge

    # 判定が工具名より前にある形式
    for value in vals[2:4]:
        judge = value.upper()
        if judge in ("OK", "NG"):
            return judge

    # 最終フォールバック：Rを除いたブロック全体
    for value in vals[1:]:
        judge = value.upper()
        if judge in ("OK", "NG"):
            return judge

    return ""


def extract_ng_tool_details(cells):
    """A端/B端CSV双方から、明示NG工具を抽出して画像1〜4へ割り当てる。

    同名工具が4回以上ある場合は、出現順の1〜4回目を画像1〜4へ割り当てる。
    4回未満または4の倍数でない工具は共通工具として扱う。
    具体工具がNGでない行では、総合判定NGを共通理由として採用する。
    工具判定自体がCSVに無い場合は、誤推定せず未確定のままにする。
    """
    vals = [str(x).strip() for x in cells]
    blocks = []
    explicit_judge_count = 0
    i = 0
    while i < len(vals):
        if vals[i].upper() != "R":
            i += 1
            continue
        j = i + 1
        while j < len(vals) and vals[j].upper() != "R":
            j += 1
        block = vals[i:j]
        name = block[4] if len(block) > 4 else ""
        judge = _tool_block_judge(block)
        if judge:
            explicit_judge_count += 1
        if name:
            blocks.append((name, judge, is_aggregate_judgement_tool(name)))
        i = j

    totals = Counter(name for name, _judge, aggregate in blocks if not aggregate)
    occurrences = Counter()
    names: list[str] = []
    seen: set[str] = set()
    image_tools: dict[int, list[str]] = {1: [], 2: [], 3: [], 4: []}
    common_tools: list[str] = []
    aggregate_ng_tools: list[str] = []

    for name, judge, aggregate in blocks:
        if aggregate:
            if judge == "NG" and name not in aggregate_ng_tools:
                aggregate_ng_tools.append(name)
            continue
        occurrences[name] += 1
        if judge != "NG":
            continue
        if name not in seen:
            seen.add(name)
            names.append(name)

        total = totals[name]
        occurrence = occurrences[name]
        if total >= 4 and total % 4 == 0:
            image_no = ((occurrence - 1) % 4) + 1
            if name not in image_tools[image_no]:
                image_tools[image_no].append(name)
        elif name not in common_tools:
            common_tools.append(name)

    # 総合判定は具体工具より情報量が少ないため、具体工具が取れた行では除外する。
    # 具体工具が無い場合だけ採用し、CSVに書かれたNG理由を消さない。
    if not names and aggregate_ng_tools:
        names.extend(aggregate_ng_tools)
        common_tools.extend(aggregate_ng_tools)

    return {
        "names": names,
        "image_tools": image_tools,
        "common_tools": common_tools,
        "explicit_judge_count": explicit_judge_count,
        "has_explicit_ng_tool": bool(names),
    }

def extract_ng_tool_names(cells):
    return extract_ng_tool_details(cells)["names"]


def parse_machine_records_from_csv(path: str) -> list[dict]:
    """検査機CSVから、有効な検査行だけを取り出す。"""
    records = []
    with open(path, "r", encoding="cp932", errors="replace", newline="") as f:
        reader = csv.reader(f)
        for row in reader:
            date_idx = None
            date_text = ""
            for i, c in enumerate(row):
                cell = str(c).strip()
                if DATE_TEXT_RE.match(cell):
                    date_idx = i
                    date_text = cell
                    break
            if date_idx is None:
                continue
            if date_idx + 3 >= len(row):
                continue
            tool_details = extract_ng_tool_details(row)
            records.append({
                "judge": normalize_machine_judge(row[date_idx + 3]),
                "date": date_text,
                "image_key": date_text_to_image_key(date_text),
                "ng_tools": tool_details["names"],
                "ng_tools_by_image": tool_details["image_tools"],
                "common_ng_tools": tool_details["common_tools"],
            })
    return records


def apply_palette_block_reverse(records, block_size=DEFAULT_BLOCK_SIZE, max_rows=DEFAULT_MAX_ROWS):
    """先頭 max_rows 件を block_size ごとに反転して返す。

    最後の不足分も、実際の個数だけで逆順にする。
    例: 17個なら 17,16,...,1 の順に反転。
    """
    if not records:
        return records
    if block_size <= 1 or max_rows <= 1:
        return records

    out = list(records)
    limit = min(len(out), max_rows)
    for start in range(0, limit, block_size):
        end = min(start + block_size, limit)
        chunk = out[start:end]
        out[start:end] = list(reversed(chunk))
    return out


# ---------------------------------------------------------------------------
# 汎用CSV読み取り（CSV結合／検査行クリーニングが使う）
# ---------------------------------------------------------------------------
def detect_encoding(path: str) -> str:
    """よくあるCSV文字コードをストリーム検証して返す。

    旧版の ``Path.read_bytes()`` は巨大CSVを判定するだけでファイル全体と同サイズの
    bytesを瞬間確保していた。V4.3では64KiBずつincremental decoderへ流し、
    判定精度（ファイル末尾まで検証）は維持したままRAMピークを固定化する。
    """
    candidates = ("utf-8-sig", "cp932", "shift_jis", "utf-8", "gb18030", "utf-16")
    for encoding in candidates:
        try:
            decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(64 * 1024)
                    if not chunk:
                        break
                    decoder.decode(chunk, final=False)
                decoder.decode(b"", final=True)
            return encoding
        except (UnicodeDecodeError, UnicodeError, LookupError):
            continue
    raise UnicodeError("無法識別文件編碼 / 文字コードを判別できません")


def detect_dialect(text: str):
    """カンマ・タブ・セミコロンを判別する。失敗したら通常のCSV扱い。"""
    sample = text[:65536]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;")
    except csv.Error:
        return csv.excel


def read_csv_rows(path: str) -> tuple[list[list[str]], str]:
    """文字コードを自動判定してCSVを全行読む。戻り値は (行リスト, 使った文字コード)。"""
    last_error: Exception | None = None
    for enc in CSV_ENCODING_CANDIDATES:
        try:
            with open(path, "r", encoding=enc, newline="") as f:
                return list(csv.reader(f)), enc
        except UnicodeDecodeError as exc:
            last_error = exc
    # どれでも読めなければ、化けても良いので cp932 で強引に読む（原版と同じ）
    with open(path, "r", encoding="cp932", errors="replace", newline="") as f:
        return list(csv.reader(f)), "cp932"
