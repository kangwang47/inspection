# -*- coding: utf-8 -*-
"""Probe追跡の中身（原版【模块11】の tracker.py / transform.py 相当）。

画面には一切依存しないので、単体でテストできる。
計算式・判定はすべて原版のまま。コメントは原版の説明を引き継いでいる。

考え方
------
Pallet は蛇行（スネーク）順に Probe が並んでいる。
1枚目のCSV（基準）で Probe_ID を P001.. と振り、
以降のラウンドで「取り出せなかった＝失敗」位置をクリックすると、
その Probe は破棄され、残りが順序を保ったまま前へ詰まる（前方圧縮）。

回収端から供給端へ戻すときに水平ミラーが起きるので、
物理座標 ↔ 基準座標の変換に apply_flip() を通す。
ミラーは2回かけると元に戻る（自己逆変換）ので、
翻転あり／なしがラウンドごとに交互になる。
"""

from __future__ import annotations

__all__ = [
    "generate_snake_positions", "snake_index_of", "position_at_snake_index",
    "apply_flip", "ProbeTracker",
    "P5_DEFAULT_WIDTH", "P5_DEFAULT_HEIGHT", "P5_DEFAULT_CAPACITY",
    "P5_ROUND_DEFAULT_FLIPPED",
    "summarize_state", "physical_map_for_display", "is_experiment_complete",
]

# ---- config 相当 ----
P5_DEFAULT_WIDTH = 20    # X: 1..20
P5_DEFAULT_HEIGHT = 25   # Y: 1..25
P5_DEFAULT_CAPACITY = P5_DEFAULT_WIDTH * P5_DEFAULT_HEIGHT  # 500

# ラウンドごとの「翻転チェックの初期値」。
# CSV1(基準・翻転なし) -> 鏡像 -> CSV2収集(翻転あり) -> 再鏡像 -> CSV3収集(翻転なし)
# …と交互になる。ラウンドNの失敗登録は「CSV(N+1)を収集する際の翻転状態」に対応する。
P5_ROUND_DEFAULT_FLIPPED = {1: True, 2: False, 3: True, 4: False}


def generate_snake_positions(width: int, height: int) -> list[tuple[int, int]]:
    """原始スネーク順で (x, y) のリストを返す。

    戻り値のリストの添字（0-based）が「スネークインデックス」。x, y は 1-indexed。
    """
    positions = []
    for y in range(1, height + 1):
        xs = range(1, width + 1) if y % 2 == 1 else range(width, 0, -1)
        for x in xs:
            positions.append((x, y))
    return positions


def snake_index_of(x: int, y: int, width: int, height: int) -> int:
    """(x, y) が原始スネーク順で何番目（0-based）かを返す。"""
    if not (1 <= x <= width and 1 <= y <= height):
        raise ValueError(f"座標が範囲外です: ({x},{y})  width={width} height={height}")

    row_start = (y - 1) * width
    offset = (x - 1) if y % 2 == 1 else (width - x)
    return row_start + offset


def position_at_snake_index(index: int, width: int, height: int) -> tuple[int, int]:
    """スネークインデックス（0-based）から (x, y) を求める（snake_index_of の逆）。"""
    capacity = width * height
    if not (0 <= index < capacity):
        raise ValueError(f"スネークインデックスが範囲外です: {index}  capacity={capacity}")

    y = index // width + 1
    offset = index % width
    x = offset + 1 if y % 2 == 1 else width - offset
    return x, y


def apply_flip(x: int, y: int, width: int, height: int, flipped: bool) -> tuple[int, int]:
    """flipped=True なら水平ミラーで変換する。False ならそのまま返す。

    水平ミラーは自己逆変換なので、「クリックされた物理座標を基準向きへ」
    「基準向きの座標を物理座標へ」の両方にこの関数を使える。
    """
    if not flipped:
        return x, y
    if not (1 <= x <= width):
        raise ValueError(f"X座標が範囲外です: {x} (width={width})")
    return width + 1 - x, y


class ProbeTracker:
    """Pallet上のProbeを、ラウンドをまたいで追跡する。"""

    def __init__(self, width: int = P5_DEFAULT_WIDTH, height: int = P5_DEFAULT_HEIGHT,
                 csv_count: int = 5):
        self.width = width
        self.height = height
        self.capacity = width * height

        # 扱うCSVの枚数（2〜5）。追跡対象のラウンド数は csv_count-1 になる
        # （CSV1→CSV2, CSV2→CSV3, ... の各取り出し）。
        if not (2 <= csv_count <= 5):
            raise ValueError(f"csv_count は2〜5である必要があります: {csv_count}")
        self.csv_count = csv_count
        self.failure_rounds = tuple(range(1, csv_count))

        # Probe_ID -> {"base_x", "base_y", "base_snake_index"}（固定、実験中不変）
        self.probes: dict[str, dict] = {}

        # 現在Pallet上に残っているProbe_IDを、原始スネーク順の相対順序で保持する
        self.current_sequence: list[str] = []

        # 失敗記録: [{"round":..., "x":..., "y":..., "probe_id":...}, ...]
        self.failures: list[dict] = []

        # ラウンドごとの失敗Probe_ID集合
        self.round_failed_probe_ids: dict[int, set] = {r: set() for r in self.failure_rounds}

        # ラウンドごとに圧縮を確定したか（二重圧縮の防止）
        self._compacted_rounds: set[int] = set()

        # 各ラウンド「開始時点」の current_sequence のスナップショット。
        # CSV_N の行順は、そのラウンド開始時点でPallet上に存在するProbeの並び
        # （＝前ラウンドまでの圧縮結果）と1対1に対応する、という前提で使う。
        self.round_start_sequence: dict[int, list[str]] = {}

    # ------------------------------------------------------------------
    # 初期化（第1次拍照 = 基準の確立）
    # ------------------------------------------------------------------
    def initialize_baseline(self, probe_count: int | None = None) -> None:
        """第1次拍照（基準）から Probe_ID (P001..) を生成する。

        probe_count 未指定なら width*height（満杯）を使う。
        """
        count = probe_count if probe_count is not None else self.capacity
        if not (0 <= count <= self.capacity):
            raise ValueError(f"probe_count が範囲外です: {count} (capacity={self.capacity})")

        self.probes = {}
        self.current_sequence = []
        for i in range(count):
            x, y = position_at_snake_index(i, self.width, self.height)
            probe_id = f"P{i + 1:03d}"
            self.probes[probe_id] = {"base_x": x, "base_y": y, "base_snake_index": i}
            self.current_sequence.append(probe_id)

        # ラウンド1は、圧縮が一度も起きていない満杯の基準状態から始まる
        self.round_start_sequence = {1: list(self.current_sequence)}

    # ------------------------------------------------------------------
    # 物理座標 -> Probe_ID
    # ------------------------------------------------------------------
    def probe_id_at_physical(self, x: int, y: int, flipped: bool) -> str | None:
        """現在のPallet状態で、物理座標 (x, y) の Probe_ID を返す。

        既に取り出されて空きになっている場合は None。
        """
        cx, cy = apply_flip(x, y, self.width, self.height, flipped)
        idx = snake_index_of(cx, cy, self.width, self.height)
        if idx >= len(self.current_sequence):
            return None
        return self.current_sequence[idx]

    def physical_position_of(self, probe_id: str, flipped: bool):
        """指定Probeが現在どこにあるかを返す。取り出し済みなら None。"""
        if probe_id not in self.current_sequence:
            return None
        idx = self.current_sequence.index(probe_id)
        cx, cy = position_at_snake_index(idx, self.width, self.height)
        return apply_flip(cx, cy, self.width, self.height, flipped)

    def current_physical_map(self, flipped: bool) -> dict[tuple[int, int], str]:
        """現在のPallet状態を「物理座標 -> Probe_ID」の辞書で返す。"""
        mapping = {}
        for idx, probe_id in enumerate(self.current_sequence):
            cx, cy = position_at_snake_index(idx, self.width, self.height)
            px, py = apply_flip(cx, cy, self.width, self.height, flipped)
            mapping[(px, py)] = probe_id
        return mapping

    # ------------------------------------------------------------------
    # 失敗の記録・取消
    # ------------------------------------------------------------------
    def record_failure(self, round_no: int, x: int, y: int, flipped: bool) -> str:
        """指定ラウンドで物理座標 (x, y) のProbeを失敗として記録し、Probe_IDを返す。"""
        if round_no not in self.failure_rounds:
            raise ValueError(
                f"round_no は {self.failure_rounds} のいずれかである必要があります: {round_no}")

        probe_id = self.probe_id_at_physical(x, y, flipped)
        if probe_id is None:
            raise ValueError(f"物理座標 ({x},{y}) には現在 Probe が存在しません。")

        if probe_id not in self.round_failed_probe_ids[round_no]:
            self.failures.append({"round": round_no, "x": x, "y": y, "probe_id": probe_id})
            self.round_failed_probe_ids[round_no].add(probe_id)
        return probe_id

    def toggle_failure(self, round_no: int, x: int, y: int, flipped: bool):
        """同じ位置をもう一度押したら取消。戻り値 (probe_id, 今失敗状態か)。"""
        probe_id = self.probe_id_at_physical(x, y, flipped)
        if probe_id is None:
            raise ValueError(f"物理座標 ({x},{y}) には現在 Probe が存在しません。")

        if probe_id in self.round_failed_probe_ids[round_no]:
            self.round_failed_probe_ids[round_no].discard(probe_id)
            self.failures = [
                f for f in self.failures
                if not (f["round"] == round_no and f["probe_id"] == probe_id)
            ]
            return probe_id, False

        self.failures.append({"round": round_no, "x": x, "y": y, "probe_id": probe_id})
        self.round_failed_probe_ids[round_no].add(probe_id)
        return probe_id, True

    # ------------------------------------------------------------------
    # ラウンド確定 -> 前方圧縮
    # ------------------------------------------------------------------
    def finalize_round(self, round_no: int) -> None:
        """そのラウンドの失敗登録が確定した後に呼ぶ。

        【重要】このラウンドで失敗登録されたProbeはその場で破棄され
        （供給端で取り出せなかったものは次の撮影前に廃棄）、以後一切
        追跡対象に含まれない（二度と再挑戦されない）。
        失敗登録されなかった（成功した）Probeだけが、原始スネーク順の
        相対順序を保ったまま次ラウンドの供給端へ引き継がれる。
        回収端→供給端の水平ミラーは物理座標の解釈の話（apply_flip）で、
        この前方圧縮のロジック自体には影響しない。
        """
        if round_no not in self.failure_rounds:
            raise ValueError(
                f"round_no は {self.failure_rounds} のいずれかである必要があります: {round_no}")
        if round_no in self._compacted_rounds:
            raise RuntimeError(f"ラウンド{round_no}は既に圧縮確定済みです。")

        failed_ids = self.round_failed_probe_ids[round_no]
        self.current_sequence = [pid for pid in self.current_sequence if pid not in failed_ids]
        self._compacted_rounds.add(round_no)

        # 次のラウンドは、今回生き残ったProbeの並びから始まる。
        # next_round=csv_count（最後のCSV自体の期待行数）はクリック対象の
        # ラウンドとしては存在しないが、行数検証・最終保持集合の算出に要る。
        next_round = round_no + 1
        if next_round <= self.csv_count:
            self.round_start_sequence[next_round] = list(self.current_sequence)

    def probe_id_for_csv_row(self, round_no: int, row_index: int) -> str:
        """そのラウンドのCSVの行番号(0-based)に対応する Probe_ID。

        CSVの行順＝そのラウンド開始時点の current_sequence 順、という前提。
        """
        sequence = self.round_start_sequence.get(round_no)
        if sequence is None:
            raise RuntimeError(f"ラウンド{round_no}の開始時点のシーケンスがまだ確定していません。")
        if not (0 <= row_index < len(sequence)):
            raise ValueError(
                f"行番号が範囲外です: round={round_no} row_index={row_index} "
                f"(そのラウンド開始時点のProbe数={len(sequence)})")
        return sequence[row_index]

    def probe_id_at_physical_for_round(self, round_no: int, x: int, y: int, flipped: bool):
        """そのラウンド"開始時点"のPallet状態で、物理座標 (x,y) の Probe_ID。

        current_sequence ではなく round_start_sequence を見るのが
        probe_id_at_physical との違い。CSVが明示的なX/Y列を持つとき用。
        """
        sequence = self.round_start_sequence.get(round_no)
        if sequence is None:
            raise RuntimeError(f"ラウンド{round_no}の開始時点のシーケンスがまだ確定していません。")

        cx, cy = apply_flip(x, y, self.width, self.height, flipped)
        idx = snake_index_of(cx, cy, self.width, self.height)
        if idx >= len(sequence):
            return None
        return sequence[idx]

    # ------------------------------------------------------------------
    # 最終判定
    # ------------------------------------------------------------------
    def compute_keep_and_failed(self):
        """一度でも失敗したProbeを全て削除対象とする。戻り値 (keep, failed)。"""
        failed = set()
        for r in self.failure_rounds:
            failed |= self.round_failed_probe_ids[r]
        keep = set(self.probes.keys()) - failed
        return keep, failed


# ---- pallet.py 相当 -------------------------------------------------------
def summarize_state(tracker: ProbeTracker, round_no: int, flipped: bool) -> dict:
    """現在のラウンド・翻転状態のもとでのPallet状態を要約する。"""
    return {
        "round": round_no,
        "flipped": flipped,
        "remaining_probes": len(tracker.current_sequence),
        "total_probes": len(tracker.probes),
        "failed_this_round": len(tracker.round_failed_probe_ids.get(round_no, set())),
    }


def physical_map_for_display(tracker: ProbeTracker, flipped: bool) -> dict:
    """Pallet盤の描画用: 物理座標 -> Probe_ID（空き位置は含まない）。"""
    return tracker.current_physical_map(flipped)


def is_experiment_complete(tracker: ProbeTracker) -> bool:
    """全ラウンドまで確定済みか（CSVの枚数に応じて可変）。"""
    return set(tracker.failure_rounds).issubset(tracker._compacted_rounds)
