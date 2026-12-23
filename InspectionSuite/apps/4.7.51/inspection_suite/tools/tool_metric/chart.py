# -*- coding: utf-8 -*-
"""グラフ描画。原版【模块03】_draw_chart の移植。

matplotlib の Figure に描くだけで、Qtには依存しない。
そのため Excel レポートへ貼る PNG も同じ関数で作れる（原版と同じ絵になる）。
"""

from __future__ import annotations

__all__ = [
    "draw_chart", "draw_tool_time_ranking", "draw_performance_overview", "draw_tool_judgement_ladder",
    "draw_tool_judgement_format",
    "CHART_TYPES", "FIT_TYPES", "OUTLIER_METHODS",
]

# 画面のコンボボックスに出す日本語の選択肢
CHART_TYPES = ["トレンド", "ヒストグラム", "箱ひげ図", "CDF"]
FIT_TYPES = ["なし", "線形", "二次", "三次"]
OUTLIER_METHODS = ["なし", "1σ", "2σ", "3σ", "4σ", "5σ", "IQR"]

_FIT_DEGREE = {"線形": 1, "二次": 2, "三次": 3}



def draw_performance_overview(figure, overview):
    """Sample総Timeの推移。性能概要専用で、外れたSampleを見つけやすくする。"""
    figure.clear()
    ax = figure.add_subplot(111)
    xs = overview.get("product_indices", [])
    ys = overview.get("totals", [])
    if not xs:
        ax.text(0.5, 0.5, "Timeデータが見つかりません。", ha="center", va="center")
        ax.set_axis_off()
        figure.tight_layout()
        return
    ax.plot(xs, ys, linewidth=1.0, alpha=0.75)
    ax.scatter(xs, ys, s=10)
    stats = overview.get("stats", {})
    if stats:
        mean = stats.get("Mean", 0.0)
        p95 = stats.get("P95", 0.0)
        ax.axhline(mean, linewidth=1.1, label=f"平均 {mean:.6g}")
        ax.axhline(p95, linestyle="--", linewidth=1.0, label=f"P95 {p95:.6g}")
    slow_pi = overview.get("slowest_product", 0)
    slow_time = overview.get("slowest_time", 0.0)
    if slow_pi:
        ax.scatter([slow_pi], [slow_time], marker="x", s=70, zorder=4)
        ax.annotate(f"#{slow_pi}  {slow_time:.6g}", (slow_pi, slow_time),
                    xytext=(8, 8), textcoords="offset points", fontsize=9)
    ax.set_xlabel("Sample / CSV順序")
    ax.set_ylabel("Sample総Time")
    ax.set_title("Sample別 検査Time推移", fontsize=10)
    ax.grid(alpha=0.22)
    ax.legend(loc="best", fontsize=8)
    figure.tight_layout()

def draw_tool_time_ranking(figure, ranking, limit=20):
    """平均Time上位の工具を横棒グラフで描く。表側には全工具を表示する。"""
    figure.clear()
    ax = figure.add_subplot(111)
    shown = list(ranking[:max(1, int(limit))])
    shown.reverse()
    names = [row["tool_name"] for row in shown]
    means = [row["Mean"] for row in shown]
    bars = ax.barh(names, means, color="#4c72b0")
    for bar, value in zip(bars, means):
        ax.text(value, bar.get_y() + bar.get_height() / 2,
                f" {value:.6g}", va="center", ha="left", fontsize=8)
    ax.set_xlabel("平均 Time")
    ax.set_title(f"工具別平均耗時ランキング（上位{len(shown)}件）", fontsize=10)
    ax.grid(axis="x", alpha=0.25)
    figure.tight_layout()


def draw_tool_judgement_ladder(figure, coverage, product_count: int):
    """工具×製品順序の判定有無を横長の天梯図として描く。

    青=OK判定、赤=NG判定、空白=その工具は判定を出していない。
    戻り値は横スクロール用の推奨キャンバスサイズ(px)。
    """
    figure.clear()
    ax = figure.add_subplot(111)
    tools = list(coverage)
    product_count = max(1, int(product_count))
    for y, row in enumerate(tools):
        states = row.get("states", {})
        ok_x = [x for x, state in states.items() if state == "OK"]
        ng_x = [x for x, state in states.items() if state == "NG"]
        if ok_x:
            ax.scatter(ok_x, [y] * len(ok_x), marker="s", s=18,
                       color="#4C78A8", linewidths=0, label="OK" if y == 0 else None)
        if ng_x:
            ax.scatter(ng_x, [y] * len(ng_x), marker="s", s=22,
                       color="#E45756", linewidths=0, label="NG" if y == 0 else None)

    ax.set_xlim(0.5, product_count + 0.5)
    ax.set_ylim(-0.8, max(0.8, len(tools) - 0.2))
    ax.set_yticks(range(len(tools)))
    ax.set_yticklabels([row["tool_name"] for row in tools], fontsize=8)
    ax.invert_yaxis()
    tick_step = max(1, product_count // 20)
    ax.set_xticks(range(1, product_count + 1, tick_step))
    ax.set_xlabel("製品 / CSV順序（横スクロール可）")
    ax.set_title("工具のOK/NG判定カバレッジ（空白=判定なし）", fontsize=10)
    ax.grid(axis="x", alpha=0.22)
    if tools:
        ax.legend(loc="upper right", fontsize=8)

    # 1製品あたり約10px。非常に長いCSVでも横スクロールで全範囲を見られる。
    width_px = max(1000, product_count * 10 + 360)
    height_px = max(420, len(tools) * 24 + 120)
    figure.set_size_inches(width_px / 100, height_px / 100, forward=True)
    figure.tight_layout()
    return width_px, height_px


def draw_tool_judgement_format(figure, format_rows):
    """代表1行のR工具ブロックを、判定あり=1／なし=0で縦に描く。"""
    figure.clear()
    ax = figure.add_subplot(111)
    rows = list(format_rows)
    if not rows:
        ax.text(0.5, 0.5, "判定対象のR工具ブロックが見つかりません。",
                ha="center", va="center")
        ax.set_axis_off()
        return 900, 520

    levels = [int(row["level"]) for row in rows]
    positions = list(range(len(rows)))
    labels = [f'R{row["r_number"]}  {row["tool_name"]}' for row in rows]
    colors = ["#4C78A8" if level else "#9AA0A6" for level in levels]

    # 工具名は横書きのまま読めるよう、工具を縦方向に並べる。
    ax.hlines(positions, 0, levels, color="#4C78A8", linewidth=1.2, alpha=0.7)
    ax.scatter(levels, positions, marker="s", s=42, c=colors, linewidths=0, zorder=3)
    ax.set_xlim(-0.08, 1.15)
    ax.set_ylim(len(rows) - 0.5, -0.5)
    ax.set_xticks([0, 1])
    ax.set_xticklabels(["0：判定なし", "1：OK / NGあり"], fontsize=10)
    ax.set_yticks(positions)
    ax.set_yticklabels(labels, fontsize=10, ha="right")
    ax.set_xlabel("判定電位", fontsize=10)
    ax.set_title("CSV工具の判定有無（代表1行のフォーマット確認）", fontsize=11)
    ax.grid(axis="x", alpha=0.3)

    width_px = 1150
    height_px = max(480, len(rows) * 34 + 110)
    figure.set_size_inches(width_px / 100, height_px / 100, forward=True)
    figure.tight_layout()
    return width_px, height_px


def draw_chart(figure, chart_type, product_indices, values, outliers, *,
               tool_name="", metric_name="", ma_window=10, fit_type="なし",
               bins=20, judge_filter="", ok_values=None, ng_values=None,
               sigma_count=0, sigma_mode="all"):
    """原版と同じ内容のグラフを figure に描く。

    judge_filter が空（＝すべて）で箱ひげ図のときだけ、OK/NG を並べて描く。
    そのため ok_values / ng_values を呼び出し側から渡す。
    """
    from core import lazy

    lazy.ensure_numpy()
    np = lazy.np

    figure.clear()
    ax = figure.add_subplot(111)

    # σラインはトレンド/ヒストグラムで共通利用。
    try:
        sigma_count = max(0, min(5, int(sigma_count)))
    except Exception:
        sigma_count = 0

    sigma_mode = str(sigma_mode or "all").lower()
    if sigma_mode not in ("all", "outer"):
        sigma_mode = "all"

    sigma_mean = sigma_sd = None
    if sigma_count > 0 and len(values) >= 1:
        sigma_arr = np.array(values, dtype=float)
        sigma_mean = float(np.mean(sigma_arr))
        sigma_sd = float(np.std(sigma_arr, ddof=1)) if len(sigma_arr) > 1 else 0.0

    if chart_type == "トレンド":
        ax.scatter(product_indices, values, s=10, color="#4c72b0", label="実測値")

        try:
            window = max(1, int(ma_window))
        except Exception:
            window = 1
        if window > 1 and len(values) >= window:
            arr = np.array(values, dtype=float)
            kernel = np.ones(window) / window
            ma = np.convolve(arr, kernel, mode="valid")
            ax.plot(product_indices[window - 1:], ma, color="#dd8452",
                    linewidth=1.6, label=f"移動平均({window})")

        fit_degree = _FIT_DEGREE.get(fit_type)
        if fit_degree and len(values) > fit_degree:
            x_arr = np.array(product_indices, dtype=float)
            y_arr = np.array(values, dtype=float)
            coeffs = np.polyfit(x_arr, y_arr, fit_degree)
            poly = np.poly1d(coeffs)
            x_fit = np.linspace(x_arr.min(), x_arr.max(), 200)
            y_pred = poly(x_arr)
            ss_res = float(np.sum((y_arr - y_pred) ** 2))
            ss_tot = float(np.sum((y_arr - np.mean(y_arr)) ** 2))
            r2 = 1 - ss_res / ss_tot if ss_tot else 0.0
            ax.plot(x_fit, poly(x_fit), color="#55a868", linewidth=1.6,
                    label=f"{fit_type}近似 (R²={r2:.3f})")

            terms = []
            degree = len(coeffs) - 1
            for idx, coef in enumerate(coeffs):
                power = degree - idx
                if power == 0:
                    terms.append(f"{coef:+.4g}")
                elif power == 1:
                    terms.append(f"{coef:+.4g}x")
                else:
                    terms.append(f"{coef:+.4g}x^{power}")
            formula = "y = " + " ".join(terms).lstrip("+") + f"\nR² = {r2:.4f}"
            ax.text(0.02, 0.98, formula, transform=ax.transAxes, va="top", ha="left",
                    fontsize=9,
                    bbox=dict(boxstyle="round", facecolor="white", alpha=0.85,
                              edgecolor="#55a868"))

        # 平均とσライン。σは凡例に入れず、右端に簡潔な式と値を直接表示する。
        # sigma_mode:
        #   all   -> 1σ～選択値まで全部表示
        #   outer -> 選択した最外層 ±nσ のみ表示
        if sigma_mean is not None and sigma_count > 0:
            ax.axhline(sigma_mean, linewidth=1.4, label="_nolegend_")
            sigma_indices = (
                range(1, sigma_count + 1)
                if sigma_mode == "all"
                else [sigma_count]
            )

            # 右側ラベル用。x座標はaxes比率で固定し、yだけデータ座標にする。
            trans = ax.get_yaxis_transform()
            ax.text(
                1.005, sigma_mean,
                f"μ = {sigma_mean:.6g}",
                transform=trans, va="center", ha="left",
                fontsize=8, clip_on=False
            )

            for sigma_n in sigma_indices:
                delta = sigma_n * sigma_sd
                lo = sigma_mean - delta
                hi = sigma_mean + delta

                ax.axhline(hi, linestyle="--", linewidth=1.0, alpha=0.85, label="_nolegend_")
                ax.axhline(lo, linestyle="--", linewidth=1.0, alpha=0.85, label="_nolegend_")

                ax.text(
                    1.005, hi,
                    f"+{sigma_n}σ = {hi:.6g}",
                    transform=trans, va="center", ha="left",
                    fontsize=8, clip_on=False
                )
                ax.text(
                    1.005, lo,
                    f"-{sigma_n}σ = {lo:.6g}",
                    transform=trans, va="center", ha="left",
                    fontsize=8, clip_on=False
                )

        if outliers:
            ax.scatter([o[0] for o in outliers], [o[1] for o in outliers],
                       marker="x", s=60, color="#c44e52", label="異常値")

        ax.set_xlabel("製品順序")
        ax.set_ylabel(metric_name or "値")
        ax.legend(loc="best", fontsize=8)

    elif chart_type == "ヒストグラム":
        try:
            bin_count = max(1, int(bins))
        except Exception:
            bin_count = 20
        counts, _edges, patches = ax.hist(values, bins=bin_count,
                                          color="#4c72b0", edgecolor="white")
        total_n = len(values)
        for count, patch in zip(counts, patches):
            if count <= 0:
                continue
            pct = count / total_n * 100.0 if total_n else 0.0
            ax.text(patch.get_x() + patch.get_width() / 2, patch.get_height(),
                    f"{pct:.1f}%", ha="center", va="bottom", fontsize=8, rotation=90)
        # ヒストグラムのσラインも同じ表示モードを使用。
        # 凡例は実測系列などだけにし、σは上端付近へ直接ラベル表示する。
        if sigma_mean is not None and sigma_count > 0:
            ax.axvline(sigma_mean, linewidth=1.4, label="_nolegend_")
            sigma_indices = (
                range(1, sigma_count + 1)
                if sigma_mode == "all"
                else [sigma_count]
            )

            trans = ax.get_xaxis_transform()
            ax.text(
                sigma_mean, 1.01,
                f"μ={sigma_mean:.6g}",
                transform=trans, va="bottom", ha="center",
                fontsize=8, rotation=90, clip_on=False
            )

            for sigma_n in sigma_indices:
                delta = sigma_n * sigma_sd
                lo = sigma_mean - delta
                hi = sigma_mean + delta
                ax.axvline(hi, linestyle="--", linewidth=1.0, alpha=0.85, label="_nolegend_")
                ax.axvline(lo, linestyle="--", linewidth=1.0, alpha=0.85, label="_nolegend_")

                ax.text(
                    hi, 1.01, f"+{sigma_n}σ={hi:.6g}",
                    transform=trans, va="bottom", ha="center",
                    fontsize=8, rotation=90, clip_on=False
                )
                ax.text(
                    lo, 1.01, f"-{sigma_n}σ={lo:.6g}",
                    transform=trans, va="bottom", ha="center",
                    fontsize=8, rotation=90, clip_on=False
                )

            # ヒストグラム自体に凡例対象があれば保持する。
            handles, labels = ax.get_legend_handles_labels()
            if labels:
                ax.legend(loc="best", fontsize=8)

        ax.set_xlabel(metric_name or "値")
        ax.set_ylabel("件数")

    elif chart_type == "箱ひげ図":
        if not judge_filter:
            data = [v for v in (ok_values or [], ng_values or []) if v]
            labels = [lbl for lbl, v in (("OK", ok_values or []), ("NG", ng_values or [])) if v]
            if data:
                _boxplot(ax, data, labels)
        else:
            _boxplot(ax, [values], [judge_filter])
        ax.set_ylabel(metric_name or "値")

    elif chart_type == "CDF":
        arr = np.sort(np.array(values, dtype=float))
        y = np.arange(1, len(arr) + 1) / len(arr) * 100.0
        ax.plot(arr, y, color="#4c72b0")
        ax.set_xlabel(metric_name or "値")
        ax.set_ylabel("累積 (%)")
        ax.grid(True, alpha=0.3)

    ax.set_title(f"{tool_name} / {metric_name}", fontsize=10)
    figure.tight_layout()


def _boxplot(ax, data, labels) -> None:
    """matplotlib のバージョンで引数名が違うので吸収する。

    3.9 以降は tick_labels、それ以前は labels。原版は tick_labels 決め打ちで、
    古い matplotlib では落ちていた。
    """
    try:
        ax.boxplot(data, tick_labels=labels)
    except TypeError:
        ax.boxplot(data, labels=labels)
