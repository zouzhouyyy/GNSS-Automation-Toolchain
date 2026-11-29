# -*- coding: utf-8 -*-
"""画 ENU 位置误差散点时序图（类似 RTKLIB rtkplot 风格）。

输入：CSV 文件，至少包含 4 列，分别代表时间、E 误差、N 误差、U 误差。
默认列名：time_h, E_m, N_m, U_m（与 ppp_analysis 输出的 *_enu.csv 一致）。

用法示例：
    python plot_enu_scatter.py AAER_enu.csv
    python plot_enu_scatter.py AAER_enu.csv --out AAER_enu.png --title "PPP ENU Position Error"
    python plot_enu_scatter.py rtk.pos --pos --time-col sow --out rtk_enu.png --title "RTK ENU Position Error"
"""
import argparse
import math
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

# 中文字体支持
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "SimSun", "sans-serif"]
plt.rcParams["axes.unicode_minus"] = False


def rms(x):
    return math.sqrt(np.mean(np.array(x) ** 2))


def read_csv(path, time_col, e_col, n_col, u_col, time_unit):
    import csv
    time, e, n, u = [], [], [], []
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                time.append(float(row[time_col]))
                e.append(float(row[e_col]))
                n.append(float(row[n_col]))
                u.append(float(row[u_col]))
            except (KeyError, ValueError):
                continue
    if not time:
        raise ValueError(f"没从 {path} 中读到有效数据，请检查列名。")
    arr = np.array([time, e, n, u])
    if time_unit == "h":
        arr[0] *= 3600.0
    elif time_unit == "min":
        arr[0] *= 60.0
    return arr


def read_rtklib_pos(path):
    """读取 RTKLIB .pos 文件，返回 [time_sow, E_m, N_m, U_m]。
    仅支持 enu 模式输出的 pos 文件（第 1 列为 GPS周秒，第 2-4 列为 E/N/U）。
    """
    time, e, n, u = [], [], [], []
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("%") or line.startswith("#"):
                continue
            toks = line.split()
            if len(toks) < 4:
                continue
            try:
                time.append(float(toks[0]))
                e.append(float(toks[1]))
                n.append(float(toks[2]))
                u.append(float(toks[3]))
            except ValueError:
                continue
    if not time:
        raise ValueError(f"没从 {path} 中读到有效 ENU 数据。")
    return np.array([time, e, n, u])


def plot_enu(data, title, subtitle, out_path, ylim=None, show_rms=True,
             figsize=(9, 5), dpi=200, marker_size=2, footer=None):
    t, e, n, u = data

    fig, ax = plt.subplots(figsize=figsize)

    ax.scatter(t, e, c="#e41a1c", s=marker_size, label="东向 E", zorder=3)
    ax.scatter(t, n, c="#4daf4a", s=marker_size, label="北向 N", zorder=3)
    ax.scatter(t, u, c="#377eb8", s=marker_size, label="天向 U", zorder=3)

    ax.axhline(0, color="gray", linewidth=0.6, linestyle="--", zorder=1)

    ax.set_title(title, fontsize=13, fontweight="bold")
    if subtitle:
        ax.set_title(f"{title}\n{subtitle}", fontsize=12)
    ax.set_xlabel("GPS 时间 (s)", fontsize=11)
    ax.set_ylabel("位置误差 (m)", fontsize=11)

    if ylim is not None:
        ax.set_ylim(ylim)

    ax.legend(loc="upper center", bbox_to_anchor=(0.5, 1.02),
              ncol=3, frameon=False, fontsize=10)
    ax.grid(True, linestyle=":", alpha=0.5, zorder=0)

    if show_rms:
        rms_e, rms_n, rms_u = rms(e), rms(n), rms(u)
        text = f"RMS:({rms_e:.4f}, {rms_n:.4f}, {rms_u:.4f}) m"
        ax.text(0.02, 0.02, text, transform=ax.transAxes,
                fontsize=10, verticalalignment="bottom",
                bbox=dict(boxstyle="round,pad=0.3", facecolor="white", alpha=0.8))

    fig.tight_layout()
    if footer:                      # 底部落款：数据来源 + 生成时间
        try:
            bottom = fig.subplotpars.bottom
            fig.subplots_adjust(bottom=min(0.86, max(bottom, 0.08) + 0.075))
        except Exception:
            pass
        txt = footer if len(footer) <= 120 else footer[:117] + "..."
        fig.text(0.012, 0.02, txt, fontsize=7, color="#6B7280",
                 ha="left", va="bottom")
    fig.savefig(out_path, dpi=dpi)
    plt.close(fig)
    print(f"已保存: {out_path}")
    print(f"RMS(E,N,U)=({rms(e):.4f}, {rms(n):.4f}, {rms(u):.4f}) m")


def main():
    parser = argparse.ArgumentParser(description="画 ENU 误差散点时序图")
    parser.add_argument("input", help="输入 CSV 或 RTKLIB .pos 文件")
    parser.add_argument("--out", "-o", help="输出图片路径（默认与输入同名 .png）")
    parser.add_argument("--title", default="ENU Position Error",
                        help="图标题（默认 ENU Position Error）")
    parser.add_argument("--subtitle", default="", help="副标题")
    parser.add_argument("--time-col", default="time_h", help="时间列名（CSV 模式）")
    parser.add_argument("--e-col", default="E_m", help="E 方向列名（CSV 模式）")
    parser.add_argument("--n-col", default="N_m", help="N 方向列名（CSV 模式）")
    parser.add_argument("--u-col", default="U_m", help="U 方向列名（CSV 模式）")
    parser.add_argument("--time-unit", default="h", choices=["s", "min", "h"],
                        help="时间列单位，程序会自动转成秒（默认 h）")
    parser.add_argument("--pos", action="store_true",
                        help="输入是 RTKLIB .pos 文件（ENU 模式输出）")
    parser.add_argument("--ylim", type=float, nargs=2, default=None,
                        help="Y 轴范围，例如 --ylim -1 1")
    parser.add_argument("--dpi", type=int, default=200, help="输出图片 DPI")
    args = parser.parse_args()

    if args.pos:
        data = read_rtklib_pos(args.input)
    else:
        data = read_csv(args.input, args.time_col, args.e_col, args.n_col, args.u_col,
                        args.time_unit)

    out_path = args.out or os.path.splitext(args.input)[0] + "_enu_plot.png"
    plot_enu(data, args.title, args.subtitle, out_path, ylim=args.ylim, dpi=args.dpi)


if __name__ == "__main__":
    main()
