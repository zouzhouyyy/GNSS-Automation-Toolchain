# -*- coding: utf-8 -*-
"""site_result_summary.py —— 把「一个测站/一天」的两条链路结果归档成夹并生成总览页

做三件事：
  1) 归档：把 GREAT-PVT 侧与 RTKLIB 侧的产物收进同一个文件夹的 01/02/03 子目录
  2) 核验：两条链路各自对真值（IGb20 / EPN 日解）算外符合；若给了第三方参考 .pos，
           再做逐历元比对（能直接看出「差的是一常数」还是「差的随机噪声」）
  3) 出图出页：一张双软件对比总览 PNG + 一个自包含（图片内嵌）的 HTML 总览页 + README.md

用法示例：
  python site_result_summary.py --station PTBB --year 2025 --doy 52 \
      --root  <软件根>/分析结果/PTBB_2025052_结果汇总 \
      --great <软件根>/分析结果/PTBB_2025052 \
      --rtk   <软件根>/分析结果/RTKLIB统一结果/PTBB_2025052_IGS \
      --ref   ./ref/PTBB00DEU_R_20250520000_01D_30S_MO.pos

说明：
  * --great / --rtk 传「源目录」时是**复制**进归档夹（原件保留）；
    若源目录就是归档夹里的 01/02 子目录本身，会自动跳过，不会自己拷自己。
  * GREAT-PVT 的 flt 第 1 列是 **GPS 周内秒**，不是日内秒（周五的数据会从 432000 起），
    本脚本已按 sow % 86400 折成日内时刻，否则时间轴会偏 120 h。
  * rnx2rtkp 的 .pos 头部按 ANSI 写路径，读它必须用 latin-1。
"""
import argparse
import base64
import json
import math
import os
import shutil
import statistics as stx
import sys
from datetime import datetime

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

A = 6378137.0
F = 1.0 / 298.257223563
E2 = F * (2 - F)
C_G, C_R, C_F = "#c0392b", "#2980b9", "#f39c12"


# ------------------------------------------------------------------ 工具
def llh2xyz(lat, lon, h):
    lat, lon = math.radians(lat), math.radians(lon)
    nn = A / math.sqrt(1 - E2 * math.sin(lat) ** 2)
    return ((nn + h) * math.cos(lat) * math.cos(lon),
            (nn + h) * math.cos(lat) * math.sin(lon),
            (nn * (1 - E2) + h) * math.sin(lat))


def xyz2llh(x, y, z):
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p)
    for _ in range(8):
        nn = A / math.sqrt(1 - E2 * math.sin(lat) ** 2)
        h = p / math.cos(lat) - nn
        lat = math.atan2(z, p * (1 - E2 * nn / (nn + h)))
    nn = A / math.sqrt(1 - E2 * math.sin(lat) ** 2)
    return math.degrees(lat), math.degrees(lon), p / math.cos(lat) - nn


def enu_conv(lat0d, lon0d):
    sl, cl = math.sin(math.radians(lat0d)), math.cos(math.radians(lat0d))
    so, co = math.sin(math.radians(lon0d)), math.cos(math.radians(lon0d))

    def conv(dx, dy, dz):
        return (-so * dx + co * dy,
                -sl * co * dx - sl * so * dy + cl * dz,
                cl * co * dx + cl * so * dy + sl * dz)
    return conv


def stats2(seq):
    if not seq:
        return [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], 0.0
    m = [stx.fmean(v[i] for v in seq) for i in range(3)]
    s = [stx.pstdev([v[i] for v in seq]) for i in range(3)]
    return m, s, math.sqrt(sum(x * x for x in m))


def num(v, p=2):
    return ("%+." + str(p) + "f") % v


def read_pos(p):
    """读 .pos（out-solformat=0），返回 [(hour, lat, lon, h, ns)]。必须按 latin-1 读。"""
    out = []
    with open(p, "r", encoding="latin-1", errors="replace") as f:
        for ln in f:
            if ln.startswith("%") or not ln.strip():
                continue
            t = ln.split()
            if len(t) < 7:
                continue
            try:
                hh, mm, ss = t[1].split(":")
                out.append((int(hh) + int(mm) / 60 + float(ss) / 3600,
                            float(t[2]), float(t[3]), float(t[4]), float(t[6])))
            except ValueError:
                continue
    return out


def read_flt(p):
    """读 GREAT-PVT 的 flt，返回 [(hour, x, y, z, amb)]。第 1 列是 GPS 周内秒。"""
    out = []
    with open(p, "r", encoding="latin-1", errors="replace") as f:
        for ln in f:
            t = ln.split()
            if len(t) < 18:
                continue
            try:
                out.append(((float(t[0]) % 86400.0) / 3600.0,
                            float(t[1]), float(t[2]), float(t[3]),
                            t[16].strip().upper()))
            except ValueError:
                continue
    return out


def pick_rtk_pos(d):
    """在 RTKLIB 结果目录里挑主结果 .pos（优先 ppp-static，其次文件名最短的）。"""
    if not d or not os.path.isdir(d):
        return None
    cands = []
    for r_, ds, fs in os.walk(d):
        for f in fs:
            if f.lower().endswith(".pos") and not f.startswith("_"):
                cands.append(os.path.join(r_, f))
    if not cands:
        return None
    cands.sort(key=lambda p: (0 if "ppp-static" in os.path.basename(p).lower() else 1,
                              len(os.path.basename(p))))
    return cands[0]


def find_flt(d):
    if not d or not os.path.isdir(d):
        return None
    for r_, ds, fs in os.walk(d):
        for f in fs:
            if f.lower().endswith(".flt"):
                return os.path.join(r_, f)
    return None


# ------------------------------------------------------------------ 归档
def pack(root, great_src, rtk_src, ref_pos, extra_great=()):
    os.makedirs(root, exist_ok=True)
    log = []

    def copy_tree(src, dst, label):
        if not src or not os.path.isdir(src):
            log.append("跳过 %s（源目录不存在）" % label)
            return
        if os.path.abspath(src) == os.path.abspath(dst):
            log.append("跳过 %s（源就是归档目录本身）" % label)
            return
        os.makedirs(dst, exist_ok=True)
        n = 0
        for r_, ds, fs in os.walk(src):
            rel = os.path.relpath(r_, src)
            tgt = os.path.join(dst, rel) if rel != "." else dst
            os.makedirs(tgt, exist_ok=True)
            for f in fs:
                shutil.copy2(os.path.join(r_, f), os.path.join(tgt, f))
                n += 1
        log.append("复制 %s → %s（%d 个文件）" % (label, os.path.basename(dst), n))

    copy_tree(great_src, os.path.join(root, "01_GREAT-PVT解算"), "GREAT-PVT 结果")
    copy_tree(rtk_src, os.path.join(root, "02_RTKLIB解算"), "RTKLIB 结果")

    d3 = os.path.join(root, "03_参考对照")
    os.makedirs(d3, exist_ok=True)
    if ref_pos and os.path.isfile(ref_pos):
        shutil.copy2(ref_pos, os.path.join(d3, "第三方参考解.pos"))
        log.append("复制参考解 → 03_参考对照/第三方参考解.pos")

    io = os.path.join(root, "01_GREAT-PVT解算", "_解算配置与原始输出")
    os.makedirs(io, exist_ok=True)
    for f in extra_great:
        if f and os.path.isfile(f):
            shutil.copy2(f, os.path.join(io, os.path.basename(f)))
            log.append("复制 %s" % os.path.basename(f))
    return log


# ------------------------------------------------------------------ 出图
def make_figure(cmp_dir, gs, rk, rf, name, title, truth_src, d2h=2.0,
                rk_llh=None, rf_llh=None):
    def tail(seq, skip=0.5, last=None):
        s = [r for r in seq if r[0] >= skip]
        if last and s:
            s = [r for r in s if r[0] >= seq[-1][0] - last]
        return s

    G1 = stats2([x[1:] for x in tail(gs)])
    G2 = stats2([x[1:] for x in tail(gs, last=d2h)])
    R1 = stats2([x[1:] for x in tail(rk)])
    R2 = stats2([x[1:] for x in tail(rk, last=d2h)])
    F1 = stats2([x[1:] for x in tail(rf)]) if rf else None

    dif = []
    if rf_llh and rk_llh:
        ra = dict((round(r[0], 6), (r[1], r[2], r[3])) for r in rk_llh)
        rb = dict((round(r[0], 6), (r[1], r[2], r[3])) for r in rf_llh)
        for h in sorted(set(ra) & set(rb)):
            if h < 0.5:
                continue
            xa, ya, za = llh2xyz(*ra[h])
            xb, yb, zb = llh2xyz(*rb[h])
            dif.append((h,) + tuple(v * 100 for v in
                                    _CONV(xa - xb, ya - yb, za - zb)))
    D = stats2([d[1:] for d in dif]) if dif else None

    fig = plt.figure(figsize=(13.5, 10.2))
    gsp = fig.add_gridspec(3, 2, hspace=0.42, wspace=0.22)

    for i, (ax_i, comp, lab) in enumerate([(0, 1, "E 东方向"), (1, 2, "N 北方向")]):
        ax = fig.add_subplot(gsp[ax_i, 0])
        if gs:
            ax.plot([x[0] for x in gs], [x[comp] for x in gs], lw=.7, color=C_G,
                    alpha=.75, label="GREAT-PVT " + lab[0])
        if rk:
            ax.plot([x[0] for x in rk], [x[comp] for x in rk], lw=.7, color=C_R,
                    alpha=.75, label="RTKLIB " + lab[0])
        ax.axhline(0, color="#2c3e50", lw=1)
        ax.axvspan(0, .5, color="#ecf0f1", zorder=0)
        ax.set_ylim(-8, 8); ax.set_ylabel("偏差 (cm)")
        ax.set_title("%s（相对真值）" % lab, fontsize=11, fontweight="bold")
        ax.legend(fontsize=9, loc="upper right"); ax.grid(alpha=.3)

    ax = fig.add_subplot(gsp[2, 0])
    if gs:
        ax.plot([x[0] for x in gs], [x[3] for x in gs], lw=.7, color=C_G,
                alpha=.75, label="GREAT-PVT U")
    if rk:
        ax.plot([x[0] for x in rk], [x[3] for x in rk], lw=.7, color=C_R,
                alpha=.75, label="RTKLIB U")
    if rf:
        ax.plot([x[0] for x in rf], [x[3] for x in rf], lw=.8, color=C_F,
                ls="--", alpha=.9, label="参考解 U")
    ax.axhline(0, color="#2c3e50", lw=1); ax.axvspan(0, .5, color="#ecf0f1", zorder=0)
    ax.set_ylabel("偏差 (cm)"); ax.set_xlabel("GPST 小时")
    ax.set_title("天顶方向 U", fontsize=11, fontweight="bold")
    ax.legend(fontsize=9, loc="upper right"); ax.grid(alpha=.3)

    ax = fig.add_subplot(gsp[0, 1])
    labels, vals, cols = [], [], []
    if gs:
        labels.append("GREAT-PVT"); vals.append(G2[0][2]); cols.append(C_G)
    if rk:
        labels.append("RTKLIB"); vals.append(R2[0][2]); cols.append(C_R)
    if F1:
        labels.append("参考解"); vals.append(F1[0][2]); cols.append(C_F)
    if labels:
        b = ax.bar(labels, vals, color=cols, width=.55)
        for bb, v in zip(b, vals):
            ax.text(bb.get_x() + bb.get_width() / 2, v + (.3 if v >= 0 else -1.1),
                    "%+.2f cm" % v, ha="center", fontsize=10, fontweight="bold")
    ax.axhline(0, color="#2c3e50", lw=1)
    ax.set_ylabel("高程偏差 U (cm)")
    ax.set_title("各链路高程偏差（末 %.0f 小时均值）" % d2h, fontsize=11, fontweight="bold")
    ax.grid(axis="y", alpha=.3)

    ax = fig.add_subplot(gsp[1, 1])
    names = ["E", "N", "U", "3D"]; w = .36
    idx = list(range(4))
    if gs:
        gv = [abs(G2[0][0]), abs(G2[0][1]), abs(G2[0][2]), G2[2]]
        ax.bar([i - w / 2 for i in idx], gv, w, label="GREAT-PVT", color=C_G)
        for i, v in zip(idx, gv):
            ax.text(i - w / 2, v + .02, "%.2f" % v, ha="center", fontsize=8)
    if rk:
        rv = [abs(R2[0][0]), abs(R2[0][1]), abs(R2[0][2]), R2[2]]
        ax.bar([i + w / 2 for i in idx], rv, w, label="RTKLIB", color=C_R)
        for i, v in zip(idx, rv):
            ax.text(i + w / 2, v + .02, "%.2f" % v, ha="center", fontsize=8)
    ax.set_xticks(idx); ax.set_xticklabels(names)
    ax.set_ylabel("偏差绝对值 (cm)")
    ax.set_title("外符合精度（末 %.0f 小时均值）" % d2h, fontsize=11, fontweight="bold")
    ax.legend(fontsize=9); ax.grid(axis="y", alpha=.3)

    ax = fig.add_subplot(gsp[2, 1])
    if dif:
        ax.plot([d[0] for d in dif], [d[1] for d in dif], lw=.7, label="E", color="#c0392b")
        ax.plot([d[0] for d in dif], [d[2] for d in dif], lw=.7, label="N", color="#27ae60")
        ax.plot([d[0] for d in dif], [d[3] for d in dif], lw=.7, label="U", color="#2980b9")
        ax.axhline(0, color="#2c3e50", lw=1)
        ax.set_xlabel("GPST 小时"); ax.set_ylabel("差值 (cm)")
        ax.set_title("本工具解 − 参考解（逐历元）", fontsize=11, fontweight="bold")
        ax.legend(fontsize=9); ax.grid(alpha=.3)
        ax.text(.02, .05,
                "U 差值 %.2f cm，离散 RMS %.2f cm\n→ %s"
                % (D[0][2], D[1][2],
                   "差一个常数 = 天线改正口径不同" if abs(D[0][2]) > 5 * D[1][2]
                   else "差值以随机噪声为主 = 解算口径相同"),
                transform=ax.transAxes, fontsize=8.5, va="bottom",
                bbox=dict(boxstyle="round", fc="#fffbe6", ec="#d4ac0d", alpha=.92))
    else:
        ax.axis("off")
        ax.text(.5, .5, "未提供参考解，跳过逐历元核验", ha="center", va="center",
                fontsize=11, color="#7f8c8d", transform=ax.transAxes)

    fig.suptitle(title + " · 真值=" + (truth_src or "—"), fontsize=13,
                 fontweight="bold", y=.975)
    out = os.path.join(cmp_dir, name)
    fig.savefig(out, dpi=135, bbox_inches="tight")
    plt.close(fig)
    return out, dict(G1=G1, G2=G2, R1=R1, R2=R2, F1=F1, D=D, ndif=len(dif))


_CONV = None   # 由 main 注入

# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description="一站双链路结果归档 + 总览")
    ap.add_argument("--station", required=True)
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--doy", type=int, required=True)
    ap.add_argument("--root", required=True, help="归档目标文件夹")
    ap.add_argument("--great", help="GREAT-PVT 结果源目录")
    ap.add_argument("--rtk", help="RTKLIB 结果源目录")
    ap.add_argument("--ref", help="第三方参考解 .pos（可选）")
    ap.add_argument("--flt", help="GREAT-PVT 的 flt（可选，画时序用）")
    ap.add_argument("--d2h", type=float, default=2.0, help="统计用的末段小时数")
    ap.add_argument("--no-pack", action="store_true", help="只出图出页，不动文件")
    a = ap.parse_args()

    global _CONV
    root = os.path.abspath(a.root)
    os.makedirs(root, exist_ok=True)

    if not a.no_pack:
        print("=== 归档 ===")
        for l in pack(root, a.great, a.rtk, a.ref,
                      extra_great=[a.flt] if a.flt else []):
            print("  ", l)

    # 真值
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "Python分析代码"))
    import ppp_truth
    tr = ppp_truth.get_truth(a.station, a.year, a.doy)
    if not tr:
        print("拿不到 %s %d-%03d 的真值，统计部分跳过" % (a.station, a.year, a.doy))
        return 1
    tx, ty, tz = tr["x"], tr["y"], tr["z"]
    lat0d, lon0d, _ = xyz2llh(tx, ty, tz)
    conv = enu_conv(lat0d, lon0d)
    _CONV = conv
    print("\n真值 %s  ->  %s" % (tr.get("source", ""), "%.8f %.8f" % (lat0d, lon0d)))

    g_dir = os.path.join(root, "01_GREAT-PVT解算")
    r_dir = os.path.join(root, "02_RTKLIB解算")
    c_dir = os.path.join(root, "00_两软件对比")
    os.makedirs(c_dir, exist_ok=True)

    gs, rk, rf = [], [], []
    rk_llh, rf_llh = [], []
    f = a.flt if (a.flt and os.path.isfile(a.flt)) else find_flt(g_dir)
    if f:
        gs = [(h,) + tuple(v * 100 for v in conv(x - tx, y - ty, z - tz))
              for h, x, y, z, amb in read_flt(f)]
        print("GREAT-PVT flt: %s（%d 历元）" % (os.path.basename(f), len(gs)))
    p = pick_rtk_pos(r_dir)
    if p:
        rk_llh = [(h, la, lo, hh) for h, la, lo, hh, ns in read_pos(p)]
        rk = [(h,) + tuple(v * 100 for v in conv(*[q - r for q, r in
                   zip(llh2xyz(la, lo, hh), (tx, ty, tz))]))
              for h, la, lo, hh in rk_llh]
        print("RTKLIB pos  : %s（%d 历元）" % (os.path.basename(p), len(rk)))
    rp = os.path.join(root, "03_参考对照", "第三方参考解.pos")
    if not os.path.isfile(rp):
        # 兼容人工放进来的参考解（名字随意，取第一个 .pos）
        dref = os.path.join(root, "03_参考对照")
        if os.path.isdir(dref):
            cand = sorted(f for f in os.listdir(dref) if f.lower().endswith(".pos"))
            if cand:
                rp = os.path.join(dref, cand[0])
    if not os.path.isfile(rp) and a.ref and os.path.isfile(a.ref):
        rp = a.ref
    if os.path.isfile(rp):
        rf_llh = [(h, la, lo, hh) for h, la, lo, hh, ns in read_pos(rp)]
        rf = [(h,) + tuple(v * 100 for v in conv(*[q - r for q, r in
                   zip(llh2xyz(la, lo, hh), (tx, ty, tz))]))
              for h, la, lo, hh in rf_llh]
        print("参考解      : %s（%d 历元）" % (os.path.basename(rp), len(rf)))
    if not gs and not rk:
        print("没有可统计的解算结果，退出")
        return 1

    png, S = make_figure(c_dir, gs, rk, rf,
                         "%s_双软件对比总览.png" % a.station,
                         "%s %d-%03d 双软件 PPP 结果对比" % (a.station, a.year, a.doy),
                         tr.get("source", ""), a.d2h,
                         rk_llh=rk_llh, rf_llh=rf_llh)

    def fmt(t):
        return "%s / %s / %s cm，3D %.2f cm" % (num(t[0][0]), num(t[0][1]),
                                                num(t[0][2]), t[2])

    print("\n=== 外符合（末 %.0f 小时均值，相对真值）===" % a.d2h)
    if gs:
        print("  GREAT-PVT :", fmt(S["G2"]))
    if rk:
        print("  RTKLIB    :", fmt(S["R2"]))
    if S["F1"]:
        print("  参考解    :", fmt(S["F1"]))
    if S["D"]:
        print("  逐历元差（本工具 − 参考解）：E %s N %s U %s cm，RMS %.2f/%.2f/%.2f"
              % (num(S["D"][0][0]), num(S["D"][0][1]), num(S["D"][0][2]), *S["D"][1]))

    # ---- HTML ----
    def b64(x):
        return "data:image/png;base64," + base64.b64encode(open(x, "rb").read()).decode()

    def fig_html(path, cap):
        if not os.path.isfile(path):
            return ""
        return ('<figure><img src="%s"><figcaption>%s</figcaption></figure>'
                % (b64(path), cap))

    def imgs(d, only_prefix=None):
        out = []
        if not os.path.isdir(d):
            return out
        for f in sorted(os.listdir(d)):
            if f.lower().endswith(".png") and (not only_prefix or f.startswith(only_prefix)):
                out.append(fig_html(os.path.join(d, f), f[:-4]))
        return out

    rows = [("<th>指标</th><th>GREAT-PVT</th><th>RTKLIB</th>")]
    def cell(t, i):
        return num(t[0][i]) if t else "—"
    rows.append("<tr><td>外符合 E / N / U（末 %.0f h，cm）</td><td class=n>%s / %s / %s</td>"
                "<td class=n>%s / %s / %s</td></tr>"
                % (a.d2h, cell(S["G2"], 0), cell(S["G2"], 1), cell(S["G2"], 2),
                   cell(S["R2"], 0), cell(S["R2"], 1), cell(S["R2"], 2)))
    rows.append("<tr><td><b>外符合 3D（cm）</b></td><td class=n><b>%s</b></td>"
                "<td class=n><b>%s</b></td></tr>"
                % (("%.2f" % S["G2"][2]) if gs else "—",
                   ("%.2f" % S["R2"][2]) if rk else "—"))
    rows.append("<tr><td>外符合 RMS E / N / U（去头 30 min，cm）</td>"
                "<td class=n>%s</td><td class=n>%s</td></tr>"
                % ("%.2f / %.2f / %.2f" % tuple(S["G1"][1]) if gs else "—",
                   "%.2f / %.2f / %.2f" % tuple(S["R1"][1]) if rk else "—"))
    if S["F1"]:
        rows.append("<tr><td>参考解外符合 E / N / U / 3D</td><td colspan=2 class=n "
                    "style='text-align:center'>%s / %s / %s / %.2f cm</td></tr>"
                    % (num(S["F1"][0][0]), num(S["F1"][0][1]), num(S["F1"][0][2]),
                       S["F1"][2]))
    if S["D"]:
        rows.append("<tr><td>逐历元差（本工具 − 参考解，%d 历元）</td>"
                    "<td colspan=2 class=n style='text-align:center'>"
                    "E %s / N %s / U %s cm，离散 RMS %.2f / %.2f / %.2f cm</td></tr>"
                    % (S["ndif"], num(S["D"][0][0]), num(S["D"][0][1]), num(S["D"][0][2]),
                       *S["D"][1]))

    css = """
body{font:15px/1.8 "Microsoft YaHei","PingFang SC",sans-serif;color:#222;background:#f5f6f8;margin:0}
.wrap{max-width:1180px;margin:0 auto;padding:26px 30px 70px}
h1{font-size:26px;margin:0 0 6px;color:#123}
h2{font-size:19px;margin:34px 0 12px;padding-left:11px;border-left:5px solid #2980b9;color:#123}
.sub{color:#7f8c8d;font-size:13.5px;margin-bottom:22px}
table{border-collapse:collapse;width:100%;background:#fff;font-size:13.5px;margin:10px 0}
th,td{border:1px solid #dfe3e8;padding:7px 10px;text-align:left}
th{background:#eef2f7;font-weight:600}
td.n{text-align:right;font-variant-numeric:tabular-nums}
figure{margin:14px 0;background:#fff;border:1px solid #e1e4e8;border-radius:10px;padding:12px}
figure img{width:100%;display:block;border-radius:6px}
figcaption{font-size:12.5px;color:#7f8c8d;margin-top:8px;text-align:center}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media(max-width:900px){.grid2{grid-template-columns:1fr}}
.box{padding:13px 18px;margin:14px 0;border-radius:8px;background:#eaf2f8;border-left:5px solid #2980b9}
code{background:#eef1f4;padding:1px 5px;border-radius:4px;font-size:13px}
"""
    html = ("""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>%s %d-%03d 结果汇总</title><style>%s</style></head><body><div class="wrap">
<h1>%s %d-%03d 全流程结果汇总</h1>
<div class="sub">汇集时间 %s · 真值来源 %s · 统计口径：末 %.0f 小时均值</div>
<h2>一、两链路外符合对比</h2>
<table>%s</table>
<h2>二、对比总览图</h2>
%s
<h2>三、GREAT-PVT 链路</h2><div class="grid2">%s</div>
<h2>四、RTKLIB 链路</h2><div class="grid2">%s</div>
<h2>五、参考对照</h2>%s
<div class="box">口径提醒：内符合精度（相对本站最终解均值）会小到亚毫米级，
<b>不是</b>外部精度；对外精度请用本页表格里的「外符合」一行。</div>
</div></body></html>""" % (
        a.station, a.year, a.doy, css,
        a.station, a.year, a.doy, datetime.now().strftime("%Y-%m-%d %H:%M"),
        tr.get("source", ""), a.d2h,
        "".join(rows),
        fig_html(png, "双软件对比总览"),
        "".join(imgs(g_dir)), "".join(imgs(r_dir)),
        "".join(imgs(os.path.join(root, "03_参考对照"))),
    ))
    hp = os.path.join(root, "%s结果总览_自动生成.html" % a.station)
    open(hp, "w", encoding="utf-8").write(html)
    print("\nHTML :", hp, "%.1f KB" % (os.path.getsize(hp) / 1024))
    json.dump({k: v for k, v in S.items() if k != "D" or True},
              open(os.path.join(root, "_stats.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
