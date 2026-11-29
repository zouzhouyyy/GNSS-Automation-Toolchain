# -*- coding: utf-8 -*-
"""解析 GREAT-PVT 的 FLT 结果文件，计算 PPP 收敛与精度指标，并绘图。
FLT 列（A.3）：1 SOW  2 X  3 Y  4 Z  5 Vx  6 Vy  7 Vz  8 Xrms  9 Yrms  10 Zrms
               11 Vxrms 12 Vyrms 13 Vzrms 14 NSat 15 PDOP 16 sigma0 17 AmbStatus 18 Ratio 19 Quality
"""
import sys, os, json, math, glob, time, re
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# 保证能导入同目录的 plot_enu_scatter（GUI 调用时工作目录可能不是本目录）
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

# 中文字体
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "SimSun", "sans-serif"]
plt.rcParams["axes.unicode_minus"] = False

def ecef_to_lla(x, y, z):
    a = 6378137.0
    f = 1 / 298.257223563
    e2 = f * (2 - f)
    b = a * (1 - f)
    ep2 = (a * a - b * b) / (b * b)
    p = math.hypot(x, y)
    th = math.atan2(a * z, b * p)
    lon = math.atan2(y, x)
    lat = math.atan2(z + ep2 * b * math.sin(th) ** 3, p - e2 * a * math.cos(th) ** 3)
    N = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    h = p / math.cos(lat) - N
    return math.degrees(lat), math.degrees(lon), h

def enu_basis(lat, lon):
    s_lat, c_lat = math.sin(lat), math.cos(lat)
    s_lon, c_lon = math.sin(lon), math.cos(lon)
    e = (-s_lon, c_lon, 0.0)
    n = (-s_lat * c_lon, -s_lat * s_lon, c_lat)
    u = (c_lat * c_lon, c_lat * s_lon, s_lat)
    return e, n, u

def _flt_float(toks, i, default=0.0):
    """安全取第 i 个 token 转 float；越界/非法时返回 default（兼容老版少列 flt）。"""
    try:
        return float(toks[i])
    except (IndexError, ValueError):
        return default


def parse_flt(path):
    epochs = []
    with open(path, "r", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line or line[0] in "#%":
                continue
            toks = line.split()
            if len(toks) < 17:
                continue
            try:
                sow = float(toks[0])
                x, y, z = float(toks[1]), float(toks[2]), float(toks[3])
                xr, yr, zr = float(toks[7]), float(toks[8]), float(toks[9])
                nsat = int(float(toks[13]))
                pdop = float(toks[14])
                amb = toks[16].strip()
            except ValueError:
                continue

            # 新增字段：sigma0(15) / Ratio(17) / Quality(18)
            # 老版本 FLT 可能没有这几列，缺列时给 0.0，保证向后兼容不报错。
            epochs.append(dict(sow=sow, x=x, y=y, z=z, xr=xr, yr=yr, zr=zr,
                               nsat=nsat, pdop=pdop, amb=amb,
                               sigma0=_flt_float(toks, 15),
                               ratio=_flt_float(toks, 17),
                               quality=_flt_float(toks, 18)))
    return epochs

def analyze(flt_path, station):
    epochs = parse_flt(flt_path)
    if len(epochs) < 10:
        return None
    # 最终收敛位置：取最后 30 分钟（60 个历元 @30s）均值
    tail = epochs[-60:]
    xf = sum(e["x"] for e in tail) / len(tail)
    yf = sum(e["y"] for e in tail) / len(tail)
    zf = sum(e["z"] for e in tail) / len(tail)
    lat, lon, h = ecef_to_lla(xf, yf, zf)
    e_, n_, u_ = enu_basis(math.radians(lat), math.radians(lon))

    times = []
    enu = []
    sow_abs = []
    nsat_seq = []
    pdop_seq = []
    amb_seq = []
    err3d_seq = []
    # 新增序列：sigma0 / Ratio / Quality / 形式精度(XYZ-RMS)
    sigma0_seq = []
    ratio_seq = []
    quality_seq = []
    xr_seq, yr_seq, zr_seq = [], [], []
    for e in epochs:
        dx, dy, dz = e["x"] - xf, e["y"] - yf, e["z"] - zf
        de = dx * e_[0] + dy * e_[1] + dz * e_[2]
        dn = dx * n_[0] + dy * n_[1] + dz * n_[2]
        du = dx * u_[0] + dy * u_[1] + dz * u_[2]
        times.append((e["sow"] - epochs[0]["sow"]) / 3600.0)  # 相对小时
        sow_abs.append(e["sow"])                              # 绝对 GPS 周秒
        enu.append((de, dn, du))
        nsat_seq.append(e["nsat"])
        pdop_seq.append(e["pdop"])
        amb_seq.append(e["amb"])
        err3d_seq.append(math.hypot(de, dn, du))
        sigma0_seq.append(e.get("sigma0", 0.0))
        ratio_seq.append(e.get("ratio", 0.0))
        quality_seq.append(e.get("quality", 0.0))
        xr_seq.append(e["xr"])
        yr_seq.append(e["yr"])
        zr_seq.append(e["zr"])

    # 收敛时间：3D 误差持续 < 0.1 m（连续 20 个历元=10分钟）
    conv = None
    for i in range(len(enu)):
        de, dn, du = enu[i]
        err3 = math.hypot(de, dn, du)
        if err3 < 0.1 and i + 20 < len(enu):
            ok = all(math.hypot(*enu[j]) < 0.1 for j in range(i, i + 20))
            if ok:
                conv = times[i]
                break
    # 最后 1 小时 RMS（相对最终解，反映收敛后残差）
    last_h = enu[-120:]
    rms_e = math.sqrt(sum(x[0] ** 2 for x in last_h) / len(last_h))
    rms_n = math.sqrt(sum(x[1] ** 2 for x in last_h) / len(last_h))
    rms_u = math.sqrt(sum(x[2] ** 2 for x in last_h) / len(last_h))
    # 最后 1 小时形式精度（滤波器协方差，3D sigma）
    tail_f = epochs[-120:]
    sx = sum(e["xr"] for e in tail_f) / len(tail_f)
    sy = sum(e["yr"] for e in tail_f) / len(tail_f)
    sz = sum(e["zr"] for e in tail_f) / len(tail_f)
    formal_3d = math.sqrt(sx ** 2 + sy ** 2 + sz ** 2)
    formal_h = math.sqrt(sx ** 2 + sy ** 2)
    # 固定率
    fixed = sum(1 for e in epochs if e["amb"].upper() in ("FIX", "FIXED"))
    fix_rate = fixed / len(epochs) * 100
    # 平均卫星数
    avg_nsat = sum(e["nsat"] for e in epochs) / len(epochs)
    # 平均 PDOP
    avg_pdop = sum(e["pdop"] for e in epochs) / len(epochs)
    # 平均 sigma0（验后单位权中误差，反映观测残差整体健康度）
    avg_sigma0 = sum(sigma0_seq) / len(sigma0_seq) if sigma0_seq else 0.0
    # Ratio 只统计成功固定的历元（Float 历元 Ratio 恒为 0，混进来会把均值拉低）
    fixed_ratio = [v for v, a in zip(ratio_seq, amb_seq)
                   if a.upper() in ("FIX", "FIXED") and v > 0]
    avg_ratio = sum(fixed_ratio) / len(fixed_ratio) if fixed_ratio else 0.0
    max_ratio = max(fixed_ratio) if fixed_ratio else 0.0

    return dict(station=station, src=os.path.abspath(flt_path),
                n_epoch=len(epochs), lat=lat, lon=lon, h=h,
                x=xf, y=yf, z=zf, conv_h=conv, rms_e=rms_e, rms_n=rms_n, rms_u=rms_u,
                formal_3d=formal_3d, formal_h=formal_h,
                fix_rate=fix_rate, avg_nsat=avg_nsat, times=times, enu=enu,
                sow=sow_abs, nsat_seq=nsat_seq, pdop_seq=pdop_seq,
                amb_seq=amb_seq, err3d_seq=err3d_seq,
                sigma0_seq=sigma0_seq, ratio_seq=ratio_seq, quality_seq=quality_seq,
                xr_seq=xr_seq, yr_seq=yr_seq, zr_seq=zr_seq,
                avg_pdop=avg_pdop, avg_sigma0=avg_sigma0,
                avg_ratio=avg_ratio, max_ratio=max_ratio)


def export_enu_csv(r, out_dir="."):
    """把 ENU 误差序列导出为 CSV（time_h,E_m,N_m,U_m），与 C++ 版格式一致。"""
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{r['station']}_enu.csv")
    with open(path, "w", encoding="utf-8") as f:
        f.write("time_h,E_m,N_m,U_m\n")
        for t, (de, dn, du) in zip(r["times"], r["enu"]):
            f.write(f"{t:.6f},{de:.6f},{dn:.6f},{du:.6f}\n")
    return path


def auto_ylim(e, n, u, pct=98, floor=0.2, pad=1.25):
    """按分位数自动定 Y 轴范围，避免收敛前的巨大误差把图压扁。"""
    import numpy as np
    allv = np.concatenate([np.abs(np.asarray(e)),
                           np.abs(np.asarray(n)),
                           np.abs(np.asarray(u))])
    lim = float(np.percentile(allv, pct)) * pad
    lim = max(lim, floor)
    return (-lim, lim)


# ============ 出图落款：每张图底部标注「数据来源 + 生成时间」============
# 一次运行生成的所有图共用同一时间戳，方便按批次归档/写论文时说明图是哪天出的。
RUN_STAMP = time.strftime("%Y-%m-%d %H:%M:%S")
TOOL_NAME = "GREAT-PVT 自动化可视化工具"


def _shorten(p, keep=2):
    """长路径压成 上级目录\\文件名，避免脚注把图撑宽。"""
    try:
        p = os.path.abspath(str(p))
        parts = p.replace("/", os.sep).split(os.sep)
        return os.sep.join(parts[-keep:]) if len(parts) > keep else p
    except Exception:
        return str(p)


def _src_of(r):
    """从 analyze() 的结果里拼出数据来源说明：站名 · 观测日期 · 结果文件名。"""
    st = r.get("station", "?")
    fp = r.get("src") or ""
    name = os.path.basename(fp) if fp else "?"
    m = re.search(r"(\d{4})(\d{3})(?!\d)", fp)      # 路径里的 2025080 = 年 + 年积日
    day = ("%s年第%d天" % (m.group(1), int(m.group(2)))) if m else ""
    return " · ".join([x for x in (st, day, name) if x])


def save_fig(fig, path, source, dpi=130):
    """统一保存：底部左侧写数据来源，右侧写生成时间与工具名。

    放在这里统一处理，是为了每张图都有落款、且样式一致；
    source 描述这张图的来历，例如 "AAER · 2025年第80天 · AAER-PPP_sta_DF_Fixed.flt"
    """
    try:
        fig.tight_layout()
    except Exception:
        pass
    # 给脚注腾地方：把绘图区底部往上抬一点
    try:
        bottom = fig.subplotpars.bottom
        fig.subplots_adjust(bottom=min(0.86, max(bottom, 0.08) + 0.075))
    except Exception:
        pass
    src = "来源：" + str(source)
    if len(src) > 120:
        src = src[:117] + "..."
    t1 = fig.text(0.012, 0.02, src, fontsize=7, color="#6B7280",
                  ha="left", va="bottom")
    t2 = fig.text(0.988, 0.02, "生成时间：%s · %s" % (RUN_STAMP, TOOL_NAME),
                  fontsize=7, color="#6B7280", ha="right", va="bottom")
    # 图窄、文字长时左右两段可能重叠：用字符数估算宽度（不渲染）。
    # 原来每次 save_fig 都 fig.canvas.draw() 强制整图渲染只为量文字宽度，
    # 单图就 ~70ms，批量出图时积少成多；改成纯估算后零渲染开销。
    try:
        _dpi = float(getattr(fig, "dpi", 130))
        _fw = fig.get_size_inches()[0] * _dpi          # 图宽（像素）
        _cw = 7.0 * _dpi / 72.0 * 0.6                  # 7pt 字每字符约 0.6 字宽
        _left_right = 0.012 * _fw + len(t1.get_text()) * _cw
        _right_left = 0.988 * _fw - len(t2.get_text()) * _cw
        if _left_right > _right_left:
            t1.set_position((0.012, 0.036))
            t2.set_ha("left")
            t2.set_position((0.012, 0.012))
    except Exception:
        pass
    fig.savefig(path, dpi=dpi)
    plt.close(fig)
    return path


def plot_station_scatter(r, out_dir="."):
    """画 ENU 误差散点时序图（rtkplot 风格），与折线图配套生成。"""
    from plot_enu_scatter import plot_enu

    sow = r["sow"]                       # 绝对 GPS 周秒
    e_list = [x[0] for x in r["enu"]]
    n_list = [x[1] for x in r["enu"]]
    u_list = [x[2] for x in r["enu"]]
    data = [sow, e_list, n_list, u_list]

    out_path = os.path.join(out_dir, f"{r['station']}_enu_scatter.png")
    plot_enu(
        data,
        title=f"{r['station']}  ENU 位置误差",
        subtitle=f"历元 {r['n_epoch']} 个 · 固定率 {r['fix_rate']:.1f}%",
        out_path=out_path,
        ylim=auto_ylim(e_list, n_list, u_list),
        footer="来源：%s · 生成时间：%s · %s" % (_src_of(r), RUN_STAMP, TOOL_NAME),
    )
    return out_path


def plot_nsat_time(r, out_dir="."):
    """图2-1：解算过程中可视卫星数随时间变化。"""
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.plot(r["sow"], r["nsat_seq"], lw=0.7, color="#1f77b4")
    ax.set_xlabel("时间 / s")
    ax.set_ylabel("可见卫星数")
    ax.set_title(f"{r['station']}  解算过程中可视卫星数变化")
    ax.grid(alpha=0.3)
    out = os.path.join(out_dir, f"{r['station']}_nsat.png")
    save_fig(fig, out, _src_of(r))
    return out


def plot_dop(r, out_dir="."):
    """卫星数 + PDOP 双轴时序图（借鉴 RTKPLOT 的 DOPS 图）。

    卫星多不代表几何好，把 NSAT 和 PDOP 画在一张图上才能看出
    "卫星数掉了几颗时几何结构有没有跟着恶化"。
    """
    fig, ax1 = plt.subplots(figsize=(9, 4))
    ax1.plot(r["sow"], r["nsat_seq"], lw=0.7, color="#1f77b4",
             label="可见卫星数")
    ax1.set_xlabel("时间 / s（GPS 周秒）")
    ax1.set_ylabel("可见卫星数", color="#1f77b4")
    ax1.tick_params(axis="y", labelcolor="#1f77b4")
    ax1.grid(alpha=0.3)

    ax2 = ax1.twinx()
    ax2.plot(r["sow"], r["pdop_seq"], lw=0.7, color="#d62728",
             label="PDOP")
    ax2.set_ylabel("PDOP", color="#d62728")
    ax2.tick_params(axis="y", labelcolor="#d62728")

    lines = ax1.get_lines() + ax2.get_lines()
    ax1.legend(lines, [l.get_label() for l in lines],
               loc="upper right", fontsize=8)
    ax1.set_title(f"{r['station']}  卫星数与 PDOP 变化（RTKPLOT 风格）")
    fig.tight_layout()
    out = os.path.join(out_dir, f"{r['station']}_dop.png")
    save_fig(fig, out, _src_of(r))
    return out


def plot_convergence(r, out_dir="."):
    """图2-2 + 图2-4：3D 误差收敛曲线（线性 + 对数坐标）。"""
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(9, 7))
    ax1.plot(r["sow"], r["err3d_seq"], lw=0.8, color="#d62728")
    ax1.set_xlabel("时间 / s")
    ax1.set_ylabel("3D 位置误差 / m")
    ax1.set_title(f"{r['station']}  GREAT-PVT 静态 PPP 收敛过程")
    ax1.grid(alpha=0.3)

    ax2.plot(r["sow"], r["err3d_seq"], lw=0.8, color="#d62728")
    ax2.set_yscale("log")
    ax2.set_xlabel("时间 / s")
    ax2.set_ylabel("3D 位置误差 / m（对数坐标）")
    ax2.set_title("3D RMS 误差收敛过程（对数坐标）")
    ax2.grid(alpha=0.3, which="both")

    out = os.path.join(out_dir, f"{r['station']}_convergence.png")
    save_fig(fig, out, _src_of(r))
    return out


def plot_amb_status(r, out_dir="."):
    """图2-3 / 图2-5：模糊度固定状态随时间变化（阶跃图）。"""
    fig, ax = plt.subplots(figsize=(9, 4))
    fix_y = [1 if a.upper() in ("FIX", "FIXED") else 0 for a in r["amb_seq"]]
    ax.step(r["sow"], fix_y, where="post", lw=1.0, color="#2ca02c")
    ax.set_yticks([0, 1])
    ax.set_yticklabels(["Float", "Fixed"])
    ax.set_ylim(-0.1, 1.1)
    ax.set_xlabel("时间 / s")
    ax.set_ylabel("模糊度状态")
    ax.set_title(f"{r['station']}  模糊度固定状态随时间变化")
    ax.grid(alpha=0.3)
    out = os.path.join(out_dir, f"{r['station']}_amb.png")
    save_fig(fig, out, _src_of(r))
    return out


def _station_tag(stations, max_show=6):
    """给汇总图文件名用的站名标签：VAIN-ZIM2-ENAO。
    站太多时只列前 max_show 个并补'等N站'，避免文件名爆炸。"""
    sts = [str(s) for s in stations if s]
    if not sts:
        return ""
    if len(sts) <= max_show:
        return "-".join(sts)
    return "-".join(sts[:max_show]) + f"_等{len(sts)}站"


def _station_title(stations, max_show=8):
    """图标题里用的站名串：VAIN / ZIM2 / ENAO（多了补'等N站'）。"""
    sts = [str(s) for s in stations if s]
    if not sts:
        return ""
    if len(sts) <= max_show:
        return " / ".join(sts)
    return " / ".join(sts[:max_show]) + f" 等 {len(sts)} 站"


def plot_comparison_bar(results, out_dir="."):
    """图2-6：多站解算结果对比柱状图（收敛时间 / 固定率 / 平均卫星数）。"""
    import numpy as np
    stations = list(results.keys())
    if not stations:
        return None
    # 收敛时间用分钟；未收敛的站置 0
    conv = [results[s]["conv_h"] * 60.0 if results[s]["conv_h"] is not None else 0
            for s in stations]
    fix = [results[s]["fix_rate"] for s in stations]
    nsat = [results[s]["avg_nsat"] for s in stations]

    x = np.arange(len(stations))
    width = 0.27
    fig, ax = plt.subplots(figsize=(8, 5))
    ax.bar(x - width, conv, width, label="收敛时间 / min", color="#1f77b4")
    ax.bar(x,         fix,  width, label="固定率 / %",     color="#d62728")
    ax.bar(x + width, nsat, width, label="平均卫星数",     color="#2ca02c")
    ax.set_xticks(x)
    ax.set_xticklabels(stations)
    # 标题直接写出参与对比的站，缩略图/截图里也能一眼看清
    ax.set_title("各站解算结果对比（%s）" % _station_title(stations))
    ax.legend()
    ax.grid(alpha=0.3, axis="y")
    # 文件名带上站名，不用点开图就知道是哪几个站
    tag = _station_tag(stations)
    out = os.path.join(out_dir, f"results_comparison_{tag}.png" if tag
                       else "results_comparison.png")
    names = sorted({os.path.basename(results[s].get("src", ""))
                    for s in stations if results[s].get("src")})
    save_fig(fig, out, "多站对比 %s · %s" % ("/".join(stations), "/".join(names)))
    return out


def plot_ratio(r, out_dir="."):
    """模糊度固定 Ratio 值随时间变化（只画成功固定的历元，Float 历元 Ratio 为 0）。"""
    sow_fix, ratio_fix = [], []
    for s, a, v in zip(r["sow"], r["amb_seq"], r["ratio_seq"]):
        if a.upper() in ("FIX", "FIXED") and v > 0:
            sow_fix.append(s)
            ratio_fix.append(v)
    fig, ax = plt.subplots(figsize=(9, 4))
    if ratio_fix:
        ax.plot(sow_fix, ratio_fix, lw=0.8, color="#9467bd", marker=".", ms=2)
        ax.axhline(3.0, color="gray", ls="--", lw=0.8, label="常用阈值 3.0")
        ax.legend(fontsize=8)
    else:
        ax.text(0.5, 0.5, "本组解算无固定历元（Ratio 全为 0）",
                ha="center", va="center", transform=ax.transAxes)
    ax.set_xlabel("时间 / s")
    ax.set_ylabel("Ratio")
    ax.set_title(f"{r['station']}  模糊度固定 Ratio 值（均值 {r['avg_ratio']:.2f}）")
    ax.grid(alpha=0.3)
    out = os.path.join(out_dir, f"{r['station']}_ratio.png")
    save_fig(fig, out, _src_of(r))
    return out


def plot_sigma0(r, out_dir="."):
    """sigma0（单位权标准差）随时间变化。
    依据 GREAT-PVT 手册，sigma0 = Unit weight standard deviation，是**无量纲**量，
    接近 1 说明先验随机模型与实际情况相符；明显大于 1 说明先验噪声给的偏乐观。
    （早期版本这里标成了 m，是错的，已修正。）"""
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.plot(r["sow"], r["sigma0_seq"], lw=0.7, color="#8c564b")
    ax.axhline(1.0, color="gray", ls="--", lw=0.8, label="理想值 1.0")
    ax.legend(fontsize=8)
    ax.set_xlabel("时间 / s")
    ax.set_ylabel("sigma0（无量纲）")
    ax.set_title(f"{r['station']}  单位权标准差 sigma0（均值 {r['avg_sigma0']:.2f}，接近 1 为佳）")
    ax.grid(alpha=0.3)
    out = os.path.join(out_dir, f"{r['station']}_sigma0.png")
    save_fig(fig, out, _src_of(r))
    return out


def plot_horizontal_scatter(r, out_dir="."):
    """水平误差散点分布（E-N 俯视图），直观看出收敛后的离散程度。"""
    e_list = [x[0] for x in r["enu"]]
    n_list = [x[1] for x in r["enu"]]
    fig, ax = plt.subplots(figsize=(6, 6))
    ax.scatter(e_list, n_list, s=4, alpha=0.4, color="#1f77b4")
    ax.axhline(0, color="gray", lw=0.6)
    ax.axvline(0, color="gray", lw=0.6)
    th = [i * math.pi / 180 for i in range(361)]      # 2 cm 参考圈
    ax.plot([0.02 * math.cos(t) for t in th], [0.02 * math.sin(t) for t in th],
            ls="--", lw=0.8, color="#d62728", label="2 cm 参考圈")
    ax.set_xlabel("E 方向误差 / m")
    ax.set_ylabel("N 方向误差 / m")
    ax.set_title(f"{r['station']}  水平误差分布（俯视）")
    ax.set_aspect("equal", adjustable="datalim")
    # 按分位数自动定显示范围：收敛前的离群点会把坐标轴拉得很大，
    # 导致收敛后的密集点挤在原点看不清，这里截到 95% 分位的 1.5 倍。
    import numpy as np
    allv = np.abs(np.concatenate([np.asarray(e_list), np.asarray(n_list)]))
    lim = max(0.03, float(np.percentile(allv, 95)) * 1.5)
    ax.set_xlim(-lim, lim)
    ax.set_ylim(-lim, lim)
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3)
    out = os.path.join(out_dir, f"{r['station']}_horiz_scatter.png")
    save_fig(fig, out, _src_of(r))
    return out


def plot_formal_rms(r, out_dir="."):
    """形式精度（滤波器给出的 X/Y/Z 分量 RMS）随时间的收敛曲线。"""
    fig, ax = plt.subplots(figsize=(9, 4))
    ax.plot(r["sow"], r["xr_seq"], lw=0.8, label="X-RMS")
    ax.plot(r["sow"], r["yr_seq"], lw=0.8, label="Y-RMS")
    ax.plot(r["sow"], r["zr_seq"], lw=0.8, label="Z-RMS")
    ax.set_xlabel("时间 / s")
    ax.set_ylabel("形式精度 / m")
    ax.set_title(f"{r['station']}  滤波器形式精度收敛过程")
    ax.legend(ncol=3, fontsize=8)
    ax.grid(alpha=0.3)
    out = os.path.join(out_dir, f"{r['station']}_formal_rms.png")
    save_fig(fig, out, _src_of(r))
    return out


def export_report(results, out_dir=".", data_desc=""):
    """生成一份人能直接读的精度统计报告（Markdown）。
    报告里额外给出可直接粘进论文三线表的数值行，省得手工抄数。"""
    os.makedirs(out_dir, exist_ok=True)
    # 文件名带上站名，不用点开就知道是哪几个站
    _tag = _station_tag(results.keys())
    path = os.path.join(out_dir, f"精度统计报告_{_tag}.md" if _tag
                        else "精度统计报告.md")
    L = []
    L.append("# GREAT-PVT 解算精度统计报告")
    L.append("")
    if _tag:
        L.append(f"- 本次参与统计的测站：**{_station_title(results.keys())}**")
    L.append(f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}")
    L.append(f"- 参与统计的测站数：{len(results)}")
    if data_desc:
        L.append(f"- 数据来源：{data_desc}")
    L.append("")
    L.append("> 口径说明（写论文前务必看清）：")
    L.append(">")
    L.append("> - **RMS_E/N/U**：收敛后相对本站最终解均值的偏差，属**内符合精度**。静态 PPP 收敛后")
    L.append(">   滤波输出非常平滑，这个值会小到亚毫米级，**不等于相对真值的外部精度**，别当外部精度写。")
    L.append("> - **形式精度3D**：来自滤波器协方差（flt 的 X/Y/Z-RMS 列的均值合成），是软件")
    L.append(">   “自己认为”的精度，通常偏乐观，只适合用来看收敛趋势。")
    L.append("> - **sigma0**：单位权标准差，**无量纲**（依据 GREAT-PVT 手册），接近 1 说明先验随机")
    L.append(">   模型合理；明显大于 1（比如 3~5）说明先验观测噪声给得偏乐观。")
    L.append("")
    L.append("## 1. 精度指标汇总")
    L.append("")
    L.append("| 测站 | 历元数 | 收敛时间/min | RMS_E/cm | RMS_N/cm | RMS_U/cm | 形式精度3D/cm | 固定率/% | 平均卫星数 | 平均PDOP | sigma0 |")
    L.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for st, r in results.items():
        conv_min = f"{r['conv_h'] * 60:.1f}" if r["conv_h"] is not None else "未收敛"
        L.append(f"| {st} | {r['n_epoch']} | {conv_min} | {r['rms_e']*100:.3f} | "
                 f"{r['rms_n']*100:.3f} | {r['rms_u']*100:.3f} | {r['formal_3d']*100:.3f} | "
                 f"{r['fix_rate']:.1f} | {r['avg_nsat']:.1f} | {r['avg_pdop']:.2f} | "
                 f"{r['avg_sigma0']:.2f} |")
    L.append("")
    L.append("## 2. 各站收敛位置（WGS-84）")
    L.append("")
    L.append("| 测站 | 纬度/° | 经度/° | 大地高/m |")
    L.append("|---|---:|---:|---:|")
    for st, r in results.items():
        L.append(f"| {st} | {r['lat']:.6f} | {r['lon']:.6f} | {r['h']:.3f} |")
    L.append("")
    L.append("## 3. 可直接粘进论文三线表的数值行")
    L.append("")
    for st, r in results.items():
        conv_min = f"{r['conv_h'] * 60:.1f}" if r["conv_h"] is not None else "—"
        L.append(f"{st} & {conv_min} & {r['rms_e']*100:.2f} & {r['rms_n']*100:.2f} & "
                 f"{r['rms_u']*100:.2f} & {r['fix_rate']:.1f} \\\\")
    L.append("")
    L.append("（列顺序：测站 & 收敛时间/min & RMS_E/cm & RMS_N/cm & RMS_U/cm & 固定率/%）")
    L.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    return path


def _collect_flts(dirs):
    """从给定的一个或多个目录里收集 *_sta_DF_Fixed.flt。
    - 目录里直接有 FLT：用它们；
    - 否则递归找 '*/result/*_sta_DF_Fixed.flt'（适配“每个站一个数据目录”的归档方式）；
    - 再不行就退化成任意位置的 FLT。
    支持传入父目录（一次扫出所有站），也支持一次传多个目录。"""
    flts = []
    for d in dirs:
        if not os.path.isdir(d):
            continue
        found = sorted(glob.glob(os.path.join(d, "*_sta_DF_Fixed.flt")))
        if not found:
            found = sorted(glob.glob(os.path.join(d, "**", "result", "*_sta_DF_Fixed.flt"), recursive=True))
        if not found:
            found = sorted(glob.glob(os.path.join(d, "**", "*_sta_DF_Fixed.flt"), recursive=True))
        # 浮点解回退：单系统配置（如 ZIM2 GPS-only）输出 *_sta_DF_Float_*.flt
        if not found:
            found = sorted(glob.glob(os.path.join(d, "*_sta_DF_Float*.flt")))
        if not found:
            found = sorted(glob.glob(os.path.join(d, "**", "result", "*_sta_DF_Float*.flt"), recursive=True))
        if not found:
            found = sorted(glob.glob(os.path.join(d, "**", "*_sta_DF_Float*.flt"), recursive=True))
        # 最后兜底：任意 *.flt（与 C++ 分析器的回退策略一致）
        if not found:
            found = sorted(glob.glob(os.path.join(d, "**", "*.flt"), recursive=True))
        flts += found
    # 去重（同一文件可能被多个目录模式匹配到）
    seen, uniq = set(), []
    for f in flts:
        rp = os.path.realpath(f)
        if rp not in seen:
            seen.add(rp)
            uniq.append(f)
    return sorted(uniq)


# ============== 外符合精度（vs 真值）==============
# 依赖 ppp_truth.py（同目录），用 EUR0OPSSNX 优先 → IGb20 备用。
# 拿不到真值就跳过，绝不让外符合报告崩溃。

def _parse_day_dirname(name):
    """从 'AAER_2025080' / 'PPPFLT_2023305' 这类目录名解析 (year, doy)。
    不在这里解析站名（站名从 flt 文件名前缀提，避免被 PPPFLT 干扰）。
    失败返回 None。"""
    m = re.search(r"(\d{4})(\d{3})$", name.strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def _flts_with_day(dirs):
    """在给定目录下扫所有 flt，返回 [(flt_path, station, year, doy)]。
    站名从 flt 文件名前 4 字符提，日期从 result 父目录的 _<YYYY><DOY> 后缀提。
    支持嵌套（如 sample_data/PPPFLT_2023305/PPPFLT_2023305/result/GODN-...flt）。"""
    out = []
    seen = set()
    for d in dirs:
        if not os.path.isdir(d):
            continue
        candidates = (glob.glob(os.path.join(d, "*_sta_DF_Fixed.flt"))
                      + glob.glob(os.path.join(d, "*_sta_DF_Fixed_*.flt"))
                      + glob.glob(os.path.join(d, "**", "result", "*_sta_DF_Fixed.flt"), recursive=True)
                      + glob.glob(os.path.join(d, "**", "result", "*_sta_DF_Fixed_*.flt"), recursive=True)
                      + glob.glob(os.path.join(d, "**", "*_sta_DF_Fixed.flt"), recursive=True)
                      + glob.glob(os.path.join(d, "**", "*_sta_DF_Fixed_*.flt"), recursive=True)
                      + glob.glob(os.path.join(d, "**", "*_sta_DF_Float*.flt"), recursive=True)
                      + glob.glob(os.path.join(d, "**", "*.flt"), recursive=True))
        for fp in candidates:
            # 排除备份目录（result_bak/_bak/old 等）
            fp_norm = fp.replace("\\", "/")
            if any(seg in fp_norm for seg in ("/result_bak", "/_bak/", "/old/", "/backup/")):
                continue
            rp = os.path.realpath(fp)
            if rp in seen:
                continue
            seen.add(rp)
            # 站名从 flt 文件名提（GODN-PPP_sta_DF_Fixed.flt → GODN）
            base = os.path.basename(fp)
            station = base.split("-")[0].split("_")[0][:4]
            if not re.match(r"^[A-Z0-9]{4}$", station):
                continue
            # 日期从 result 父目录的 _<YYYY><DOY> 提
            cur = os.path.dirname(os.path.dirname(fp))  # result 父目录
            year_doy = _parse_day_dirname(os.path.basename(cur))
            if not year_doy:
                cur2 = os.path.dirname(cur)  # 兼容嵌套
                year_doy = _parse_day_dirname(os.path.basename(cur2))
            if not year_doy:
                continue
            year, doy = year_doy
            out.append((fp, station, year, doy))
    # 排序 + 去重
    uniq, key = [], set()
    for it in out:
        k = (os.path.realpath(it[0]), it[1], it[2], it[3])
        if k in key:
            continue
        key.add(k)
        uniq.append(it)
    return uniq


def parse_flt_simple(path):
    """轻量级 flt 解析（只用前 4 列）。"""
    out = []
    with open(path, "r", errors="ignore") as f:
        for line in f:
            toks = line.split()
            if len(toks) < 4: continue
            try:
                out.append(dict(sow=float(toks[0]), x=float(toks[1]),
                                 y=float(toks[2]), z=float(toks[3])))
            except ValueError:
                continue
    return out


def external_accuracy(flt_path, station, year, doy, out_dir=".",
                      discard_min=30, last_min=30):
    """计算一个 flt 的外符合精度统计。
    1) 拿真值（ppp_truth.get_truth 优先 EUR0OPSSNX，退到 IGb20，归算到观测日）
    2) 每个历元算 ENU 偏差
    3) 抛掉前 discard_min 分钟（收敛前），用最后 last_min 分钟的均方根作"外符合 RMS"

    返回 dict（含 truth / source / rms_e/n/u / bias_e/n/u），
    没有真值返回 None。
    """
    try:
        from ppp_truth import get_truth
    except ImportError:
        try:
            sys.path.insert(0, SCRIPT_DIR)
            from ppp_truth import get_truth
        except Exception:
            return None
    truth = get_truth(station, year, doy)
    if not truth:
        return None
    eps = parse_flt_simple(flt_path)
    if not eps:
        return None
    # 站经纬（用 flt 自己的均值做 ENU 基底）
    xf = sum(e["x"] for e in eps) / len(eps)
    yf = sum(e["y"] for e in eps) / len(eps)
    zf = sum(e["z"] for e in eps) / len(eps)
    lat, lon, h = ecef_to_lla(xf, yf, zf)
    e_, n_, u_ = enu_basis(math.radians(lat), math.radians(lon))
    sow0 = eps[0]["sow"]
    enu_all = []
    for ep in eps:
        dx, dy, dz = ep["x"] - truth["x"], ep["y"] - truth["y"], ep["z"] - truth["z"]
        de = dx * e_[0] + dy * e_[1] + dz * e_[2]
        dn = dx * n_[0] + dy * n_[1] + dz * n_[2]
        du = dx * u_[0] + dy * u_[1] + dz * u_[2]
        enu_all.append((ep["sow"] - sow0, de, dn, du))
    # 抛掉前 discard_min
    keep_from = discard_min * 60
    keep = [x for x in enu_all if x[0] >= keep_from] or enu_all
    # 取最后 last_min
    last_from = keep[-1][0] - last_min * 60
    used = [x for x in keep if x[0] >= last_from] or keep
    de_s = [x[1] for x in used]
    dn_s = [x[2] for x in used]
    du_s = [x[3] for x in used]
    rms_e = math.sqrt(sum(v ** 2 for v in de_s) / len(de_s))
    rms_n = math.sqrt(sum(v ** 2 for v in dn_s) / len(dn_s))
    rms_u = math.sqrt(sum(v ** 2 for v in du_s) / len(du_s))
    rms_2d = math.sqrt(rms_e ** 2 + rms_n ** 2)
    rms_3d = math.sqrt(rms_e ** 2 + rms_n ** 2 + rms_u ** 2)
    bias_e = sum(de_s) / len(de_s)
    bias_n = sum(dn_s) / len(dn_s)
    bias_u = sum(du_s) / len(du_s)
    return dict(station=station, year=year, doy=doy, flt=flt_path,
                truth=truth, source=truth.get("source", "?"),
                frame=truth.get("frame", "?"),
                rms_e=rms_e, rms_n=rms_n, rms_u=rms_u,
                rms_2d=rms_2d, rms_3d=rms_3d,
                bias_e=bias_e, bias_n=bias_n, bias_u=bias_u,
                n_used=len(used), enu_all=enu_all,
                discard_min=discard_min, last_min=last_min,
                lat=lat, lon=lon)


def plot_external_accuracy(ext_results, out_dir="."):
    """ext_results: list of dict（external_accuracy 返回值）。
    出图：每个站一张，ENU 三分量时间序列；多站则多张子图。
    同时画一张多站外符合 RMS 柱状图 + CSV。"""
    if not ext_results:
        return None
    os.makedirs(out_dir, exist_ok=True)
    sts = [r["station"] for r in ext_results]     # 参与外符合的站名（文件名/标题要用）
    # 1) 时间序列图
    n = len(ext_results)
    fig, axes = plt.subplots(n, 1, figsize=(10, 3 * n), sharex=False)
    if n == 1:
        axes = [axes]
    for ax, r in zip(axes, ext_results):
        t_h = [x[0] / 3600.0 for x in r["enu_all"]]
        ax.plot(t_h, [x[1] * 100 for x in r["enu_all"]], lw=0.7, label="东 E", color="#185FA5")
        ax.plot(t_h, [x[2] * 100 for x in r["enu_all"]], lw=0.7, label="北 N", color="#3B6D11")
        ax.plot(t_h, [x[3] * 100 for x in r["enu_all"]], lw=0.7, label="天 U", color="#BA7517")
        ax.axhline(0, color="gray", lw=0.4, ls="--")
        # 抛掉区
        ax.axvspan(0, r["discard_min"] / 60.0, color="lightgray", alpha=0.4, label="抛掉区")
        ax.set_title(f"{r['station']}  外符合偏差 vs {r['source']}\n"
                     f"真值框架 {r['frame']}  ·  评估末 {r['last_min']} min："
                     f"RMS E={r['rms_e']*100:.2f} N={r['rms_n']*100:.2f} "
                     f"U={r['rms_u']*100:.2f} cm（{r['n_used']} 历元）")
        ax.set_xlabel("时间 / h")
        ax.set_ylabel("偏差 / cm")
        ax.legend(ncol=4, fontsize=8, loc="upper right")
        ax.grid(alpha=0.3)
    tag1 = _station_tag(sts)
    p1 = os.path.join(out_dir, f"外符合偏差_时间序列_{tag1}.png" if tag1
                      else "外符合偏差_时间序列.png")
    src_ext = "外符合 · " + "; ".join(
        "%s vs 真值%s(%s 框架)" % (r["station"], r["source"], r["frame"])
        for r in ext_results)
    save_fig(fig, p1, src_ext)
    # 2) 多站对比柱状图
    sts = [r["station"] for r in ext_results]
    fig2, ax2 = plt.subplots(figsize=(8, 4.2))
    width = 0.25
    x = list(range(len(sts)))
    ax2.bar([i - width for i in x], [r["rms_e"] * 100 for r in ext_results],
            width=width, label="E", color="#185FA5")
    ax2.bar(x, [r["rms_n"] * 100 for r in ext_results],
            width=width, label="N", color="#3B6D11")
    ax2.bar([i + width for i in x], [r["rms_u"] * 100 for r in ext_results],
            width=width, label="U", color="#BA7517")
    ax2.set_xticks(x); ax2.set_xticklabels(sts)
    ax2.set_ylabel("外符合 RMS / cm")
    ax2.set_title(f"外符合精度对比（{_station_title(sts)}）\n"
                  f"评估末 {ext_results[0]['last_min']} min，"
                  f"已抛掉前 {ext_results[0]['discard_min']} min")
    ax2.legend()
    ax2.grid(alpha=0.3, axis="y")
    tag2 = _station_tag(sts)
    p2 = os.path.join(out_dir, f"外符合精度_各站对比_{tag2}.png" if tag2
                      else "外符合精度_各站对比.png")
    save_fig(fig2, p2, src_ext)
    # 3) 写 CSV
    import csv
    p3 = os.path.join(out_dir, "外符合精度.csv")
    with open(p3, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["站", "年", "DOY", "真值源", "真值框架",
                    "外符合_RMS_E_cm", "外符合_RMS_N_cm", "外符合_RMS_U_cm",
                    "外符合_RMS_2D_cm", "外符合_RMS_3D_cm",
                    "偏差_E_cm", "偏差_N_cm", "偏差_U_cm",
                    "参与评估历元数", "评估时段_末min", "抛掉时段_前min"])
        for r in ext_results:
            w.writerow([r["station"], r["year"], r["doy"],
                        r["source"], r["frame"],
                        f"{r['rms_e']*100:.3f}", f"{r['rms_n']*100:.3f}",
                        f"{r['rms_u']*100:.3f}", f"{r['rms_2d']*100:.3f}",
                        f"{r['rms_3d']*100:.3f}",
                        f"{r['bias_e']*100:.3f}", f"{r['bias_n']*100:.3f}",
                        f"{r['bias_u']*100:.3f}",
                        r["n_used"], r["last_min"], r["discard_min"]])
    return [p1, p2, p3]


# ============== 双解叠加对比图 ==============

def load_two_flts(flt_a, flt_b, label_a, label_b):
    """读两个 flt，返回 ([(t, e, n, u) for a], [(t, e, n, u) for b])。"""
    out = []
    for fp in (flt_a, flt_b):
        eps = parse_flt_simple(fp)
        if not eps:
            return None
        # ENU 基底用各自均值
        xf = sum(e["x"] for e in eps) / len(eps)
        yf = sum(e["y"] for e in eps) / len(eps)
        zf = sum(e["z"] for e in eps) / len(eps)
        lat, lon, _ = ecef_to_lla(xf, yf, zf)
        e_, n_, u_ = enu_basis(math.radians(lat), math.radians(lon))
        sow0 = eps[0]["sow"]
        seq = []
        for ep in eps:
            dx, dy, dz = ep["x"] - xf, ep["y"] - yf, ep["z"] - zf
            seq.append(((ep["sow"] - sow0) / 3600.0,
                        (dx * e_[0] + dy * e_[1] + dz * e_[2]) * 100,
                        (dx * n_[0] + dy * n_[1] + dz * n_[2]) * 100,
                        (dx * u_[0] + dy * u_[1] + dz * u_[2]) * 100))
        out.append(seq)
    return out, (label_a, label_b)


def plot_compare_dual(flt_a, flt_b, label_a, label_b, out_dir="."):
    """两个解的 ENU 时间序列叠在一张图（3 行 × 1 列：E / N / U）。"""
    res = load_two_flts(flt_a, flt_b, label_a, label_b)
    if not res:
        return None
    seqs, (la, lb) = res
    os.makedirs(out_dir, exist_ok=True)
    fig, axes = plt.subplots(3, 1, figsize=(10, 8), sharex=True)
    titles = [("E（东）", 1), ("N（北）", 2), ("U（天）", 3)]
    colors = ["#185FA5", "#A32D2D"]
    for ax, (ttl, idx) in zip(axes, titles):
        t1 = [s[0] for s in seqs[0]]
        v1 = [s[idx] for s in seqs[0]]
        t2 = [s[0] for s in seqs[1]]
        v2 = [s[idx] for s in seqs[1]]
        ax.plot(t1, v1, lw=0.7, color=colors[0], label=la)
        ax.plot(t2, v2, lw=0.7, color=colors[1], label=lb, ls="--")
        ax.axhline(0, color="gray", lw=0.4, ls="--")
        ax.set_ylabel(f"{ttl} 偏差 / cm")
        ax.legend(loc="upper right", fontsize=9)
        ax.grid(alpha=0.3)
    axes[-1].set_xlabel("时间 / h")
    fig.suptitle(f"双解对比：{la}  vs  {lb}（相对各自最终解）", fontsize=12)
    p = os.path.join(out_dir, f"双解对比_{la}_vs_{lb}.png")
    save_fig(fig, p, "双解对比 · %s: %s  vs  %s: %s" % (
        la, os.path.basename(flt_a), lb, os.path.basename(flt_b)))
    return p


# ============== 天空图 Skyplot（P0-4）==============
# 用 IGS/精密 SP3 轨道插值卫星位置 + RINEX obs 头近似接收机位置 → az/el → 极坐标天空图。
# 精度用于展示卫星分布即可，不必做滤波。

def read_sp3(sp3_path):
    """读 SP3，返回 {sow_sec: {sat: (x, y, z)}}（米）。
    兼容两种卫星行：
      标准：P2025  3 21  0  2  0 G01 x y z clk
      紧凑：PG01  x y z clk
    SP3 位置单位是 km，统一乘 1000 转米。"""
    epochs = {}
    t0 = None
    pat_pos = re.compile(r"^P\s*([A-Z0-9]{1,2}\d{2})\s+([-\d.eE+]+)\s+([-\d.eE+]+)\s+([-\d.eE+]+)")
    for line in open(sp3_path, errors="ignore"):
        if line.startswith("*"):
            # *  2025  3 21  0  0  0.00000000  /  * 2358  0  0  0
            toks = line.split()
            if len(toks) >= 4:
                # 兼容年-月-日-时-分-秒 与 GPS周-秒 两种
                try:
                    hh = int(toks[4]) if len(toks) > 4 else int(float(toks[-1])) // 3600
                    mi = int(toks[5]) if len(toks) > 5 else 0
                    ss = int(float(toks[-1])) if "." in toks[-1] else int(toks[-1]) % 60
                except (ValueError, IndexError):
                    hh = mi = ss = 0
                t0 = hh * 3600 + mi * 60 + ss
                epochs[t0] = {}
        elif line.startswith("P"):
            m = pat_pos.match(line)
            if m:
                sat = m.group(1).strip()
                try:
                    x = float(m.group(2)) * 1000.0
                    y = float(m.group(3)) * 1000.0
                    z = float(m.group(4)) * 1000.0
                except ValueError:
                    continue
                if t0 is not None and t0 in epochs:
                    epochs[t0][sat] = (x, y, z)
    return epochs


def _doy_from_md(month, day, year):
    return (datetime.date(year, month, day) - datetime.date(year, 1, 1)).days + 1


def sat_pos_at(sp3, sec, sat):
    """在 sec（当天秒）处线性插值卫星位置。sp3: read_sp3 返回的 dict。"""
    keys = sorted(sp3.keys())
    if not keys:
        return None
    # 找 sec 前后两个历元
    before, after = None, None
    for k in keys:
        if k <= sec:
            before = k
        elif k >= sec and after is None:
            after = k
    if before is None:
        before = keys[0]
    if after is None:
        after = keys[-1]
    if before == after:
        p = sp3[before].get(sat)
        return p
    p0 = sp3[before].get(sat)
    p1 = sp3[after].get(sat)
    if not p0 or not p1:
        return None
    t = (sec - before) / (after - before)
    return (p0[0] + t * (p1[0] - p0[0]),
            p0[1] + t * (p1[1] - p0[1]),
            p0[2] + t * (p1[2] - p0[2]))


def skyplot_az_el(obs_path, sp3_path, at_hour=12.0, sat_prefix_ok=("G", "R", "E", "C", "J")):
    """读 obs 头拿接收机近似位置，在 at_hour（当天 0 时起算小时）时刻算各星 az/el。
    返回 (az_list, el_list, sat_list)。"""
    # 接收机位置
    rx = ry = rz = None
    for line in open(obs_path, errors="ignore"):
        if "APPROX POSITION XYZ" in line:
            toks = line.split()
            if len(toks) >= 3:
                try:
                    rx, ry, rz = float(toks[0]), float(toks[1]), float(toks[2])
                except ValueError:
                    pass
            break
    if rx is None:
        return None
    lat, lon, h = ecef_to_lla(rx, ry, rz)
    e_, n_, u_ = enu_basis(math.radians(lat), math.radians(lon))
    sp3 = read_sp3(sp3_path)
    if not sp3:
        return None
    sec = at_hour * 3600
    az, el, sats = [], [], []
    # 收集所有卫星号（从 SP3）
    all_sats = set()
    for d in sp3.values():
        all_sats.update(d.keys())
    for sat in sorted(all_sats):
        if not sat.startswith(sat_prefix_ok):
            continue
        p = sat_pos_at(sp3, sec, sat)
        if not p:
            continue
        dx, dy, dz = p[0] - rx, p[1] - ry, p[2] - rz
        de = dx * e_[0] + dy * e_[1] + dz * e_[2]
        dn = dx * n_[0] + dy * n_[1] + dz * n_[2]
        du = dx * u_[0] + dy * u_[1] + dz * u_[2]
        azim = (math.degrees(math.atan2(de, dn))) % 360
        elev = math.degrees(math.atan2(du, math.sqrt(de * de + dn * dn)))
        # 只保留可见星（高度角>0）
        if elev >= 0:
            az.append(azim)
            el.append(elev)
            sats.append(sat)
    return az, el, sats


def plot_skyplot(obs_path, sp3_path, out_dir=".", at_hour=12.0, station="?", fmt="png"):
    """画极坐标天空图 + 可见卫星数统计。"""
    res = skyplot_az_el(obs_path, sp3_path, at_hour=at_hour)
    if not res:
        return None
    az, el, sats = res
    if not sats:
        return None
    os.makedirs(out_dir, exist_ok=True)
    sys_color = {"G": "#185FA5", "R": "#A32D2D", "E": "#3B6D11", "C": "#BA7517", "J": "#534AB7"}
    fig = plt.figure(figsize=(7, 7))
    ax = fig.add_subplot(111, projection="polar")
    ax.set_theta_zero_location("N")   # 北在正上方
    ax.set_theta_direction(-1)         # 顺时针
    ax.set_ylim(0, 90)
    ax.set_yticks([0, 30, 60, 90])
    ax.set_yticklabels(["90°", "60°", "30°", "0°"], fontsize=8)
    for s, a, e in zip(sats, az, el):
        sysn = s[0]
        c = sys_color.get(sysn, "#888780")
        r = 90 - e  # 高度角越大越靠近圆心
        ax.plot(math.radians(a), r, "o", ms=5, color=c, alpha=0.85)
        ax.annotate(s, (math.radians(a), r), fontsize=6, color=c,
                    xytext=(3, 3), textcoords="offset points")
    ax.set_title(f"{station}  天空图（{at_hour:.0f}:00 附近，可见 {len(sats)} 星）", fontsize=11)
    leg = [plt.Line2D([0], [0], marker="o", color="w", markerfacecolor=c, ms=6, label=n)
           for n, c in [("G", "#185FA5"), ("R", "#A32D2D"), ("E", "#3B6D11"),
                        ("C", "#BA7517"), ("J", "#534AB7")]]
    ax.legend(handles=leg, loc="lower center", bbox_to_anchor=(0.5, -0.12), ncol=5, fontsize=8)
    ext = fmt if fmt in ("png", "jpg", "jpeg", "svg", "pdf") else "png"
    p = os.path.join(out_dir, f"天空图_{station}.{ext}")
    save_fig(fig, p, "%s · 观测 %s · 星历 %s · %02d:00 前后" % (
        station, os.path.basename(obs_path), os.path.basename(sp3_path),
        int(at_hour)))
    # 可见卫星数按系统统计
    from collections import Counter
    cnt = Counter(s[0] for s in sats)
    return p, dict(cnt)


# ============== 可选择的产物清单（GUI 通过 --plots 指定，不传则默认全部）==============
PLOT_CATALOG = {
    "enu":      "ENU 误差时序折线图",
    "scatter":  "ENU 散点分布图",
    "csv":      "ENU 数据 CSV",
    "nsat":     "卫星数时序图",
    "conv":     "三维误差收敛曲线",
    "amb":      "模糊度状态图",
    "ratio":    "固定 Ratio 图",
    "sigma0":   "sigma0 变化曲线",
    "horiz":    "水平误差分布图",
    "frms":     "形式精度收敛曲线",
    "bar":      "各站指标对比柱状图",
    "report":   "精度统计报告(MD)",
    "external": "外符合精度(对比真值)",
    "dual":     "双解叠加对比图",
    "json":     "统计汇总 JSON",
}
ALL_PLOT_KEYS = set(PLOT_CATALOG.keys())


def main():
    argv = list(sys.argv[1:])
    if not argv:
        argv = ["great_ppp/sample_data/PPPFLT_2023305/result", "."]
    # 解析可选 --plots 参数（逗号分隔的 key 清单），不传则默认全部产物
    plot_keys = ALL_PLOT_KEYS
    if "--plots" in argv:
        i = argv.index("--plots")
        sel = argv[i + 1] if i + 1 < len(argv) else ""
        argv = argv[:i] + argv[i + 2:]
        plot_keys = {k.strip() for k in sel.split(",") if k.strip()}
        print(f">>> 本次仅生成选中的产物：{sorted(plot_keys) if plot_keys else '（无）'}")
    out_dir = argv[-1]          # 最后一个参数固定为输出目录
    dirs = argv[:-1]            # 前面的都是“结果目录 / 数据目录 / 父目录”
    if not dirs:
        dirs = ["great_ppp/sample_data/PPPFLT_2023305/result"]
    os.makedirs(out_dir, exist_ok=True)
    # 只分析本次运行的静态双频固定解；支持多目录 / 父目录批量扫描
    flts = _collect_flts(dirs)
    print("待分析 FLT 文件:", [os.path.basename(f) for f in flts])

    # 同名站点（比如 AAER 在多个数据目录里都有）自动加“数据目录名”后缀区分，
    # 避免折线图重复画、对比柱状图被后者覆盖。
    from collections import Counter
    base_labels = [os.path.basename(fp).split("-")[0].split("_")[0][:4] for fp in flts]
    counts = Counter(base_labels)
    labeled = []  # (fp, 唯一标签)
    for fp, base in zip(flts, base_labels):
        if counts[base] > 1:
            hint = os.path.basename(os.path.dirname(os.path.dirname(fp)))  # result 的父目录即数据目录
            labeled.append((fp, f"{base}-{hint}"))
        else:
            labeled.append((fp, base))
    if len({l for _, l in labeled}) != len(labeled):
        print("⚠ 警告：存在同名站点，已用“站名-数据目录”区分，请核对对比图标签。")

    results = {}
    # ENU 折线图（ppp_results.png）：仅当勾选 enu 时才建画布
    fig, axes = None, []
    if "enu" in plot_keys:
        fig, axes = plt.subplots(len(labeled) if labeled else 1, 1,
                                 figsize=(9, 3 * max(len(labeled), 1)))
        if len(labeled) == 1:
            axes = [axes]
    # 注意：不能写成 zip(axes, labeled)——没勾 enu 时 axes 为空，zip 会让整个
    # 逐站循环一次都不执行，导致散点图/卫星数等其它图全都生成不出来。
    for i, (fp, station) in enumerate(labeled):
        ax = axes[i] if i < len(axes) else None      # 没勾 enu 时没有画布
        r = analyze(fp, station)
        if not r:
            continue
        results[station] = r
        if ax is not None:
            t = r["times"]
            ax.plot(t, [e[0] * 100 for e in r["enu"]], label="E", lw=0.8)
            ax.plot(t, [e[1] * 100 for e in r["enu"]], label="N", lw=0.8)
            ax.plot(t, [e[2] * 100 for e in r["enu"]], label="U", lw=0.8)
            ax.axhline(0, color="gray", lw=0.5)
            ax.set_title(f"{station}  PPP 静态解算误差（相对最终解）")
            ax.set_xlabel("时间 / h")
            ax.set_ylabel("误差 / cm")
            ax.legend(ncol=3, fontsize=8)
            ax.grid(alpha=0.3)

        # ENU 散点图 / CSV：按需
        if "scatter" in plot_keys or "csv" in plot_keys:
            try:
                if "csv" in plot_keys:
                    csv_path = export_enu_csv(r, out_dir)
                    print(f"  {station} → {csv_path}")
                if "scatter" in plot_keys:
                    sc_path = plot_station_scatter(r, out_dir)
                    print(f"  {station} → {sc_path}")
            except Exception as exc:
                print(f"  {station} 散点图/CSV 生成失败：{exc}")

        # 卫星数 / 收敛 / 模糊度状态 / DOPS
        try:
            if "nsat" in plot_keys:
                nsat_path = plot_nsat_time(r, out_dir)
                print(f"  {station} → {nsat_path}")
            if "dop" in plot_keys:
                dop_path = plot_dop(r, out_dir)
                print(f"  {station} → {dop_path}")
            if "conv" in plot_keys:
                conv_path = plot_convergence(r, out_dir)
                print(f"  {station} → {conv_path}")
            if "amb" in plot_keys:
                amb_path = plot_amb_status(r, out_dir)
                print(f"  {station} → {amb_path}")
        except Exception as exc:
            print(f"  {station} 过程图生成失败：{exc}")

        # Ratio / sigma0 / 水平误差分布 / 形式精度收敛
        try:
            if "ratio" in plot_keys:
                ratio_path = plot_ratio(r, out_dir)
                print(f"  {station} → {ratio_path}")
            if "sigma0" in plot_keys:
                sig_path = plot_sigma0(r, out_dir)
                print(f"  {station} → {sig_path}")
            if "horiz" in plot_keys:
                horiz_path = plot_horizontal_scatter(r, out_dir)
                print(f"  {station} → {horiz_path}")
            if "frms" in plot_keys:
                frms_path = plot_formal_rms(r, out_dir)
                print(f"  {station} → {frms_path}")
        except Exception as exc:
            print(f"  {station} 新增过程图生成失败：{exc}")

    if fig is not None:
        if results:
            tag = _station_tag(results.keys())
            plot_path = os.path.join(out_dir, f"ppp_results_{tag}.png" if tag
                                     else "ppp_results.png")
            src_all = "多站 ENU 时序 · " + "; ".join(_src_of(r) for r in results.values())
            save_fig(fig, plot_path, src_all)
            print("已保存折线图:", plot_path)
        else:
            plt.close(fig)              # 没有任何有效结果，别存空图

    # 图2-6 各站结果对比柱状图
    if "bar" in plot_keys and results:
        try:
            bar_path = plot_comparison_bar(results, out_dir)
            if bar_path:
                print("已保存对比柱状图:", bar_path)
        except Exception as exc:
            print(f"对比柱状图生成失败：{exc}")

    # 生成人能直接读的精度统计报告（Markdown，含可粘进论文的数值行）
    if "report" in plot_keys and results:
        try:
            rep_path = export_report(results, out_dir, data_desc="; ".join(dirs))
            print("已生成精度统计报告:", rep_path)
        except Exception as exc:
            print(f"精度报告生成失败：{exc}")

    # ============== 外符合精度（vs 真值，2026-09-08 新增）==============
    if "external" in plot_keys:
        try:
            print(">>> 外符合段开始", flush=True)
            flts_with_day = _flts_with_day(dirs)
            print(f">>> 找到带日期的 FLT: {len(flts_with_day)} 个", flush=True)
            if flts_with_day:
                ext_results = []
                for fp, station, year, doy in flts_with_day:
                    r = external_accuracy(fp, station, year, doy, out_dir)
                    if r:
                        ext_results.append(r)
                        print(f"  外符合 {station} {year}年第{doy:03d}天："
                              f"RMS E={r['rms_e']*100:.2f} N={r['rms_n']*100:.2f} "
                              f"U={r['rms_u']*100:.2f} cm（真值 {r['source']}）")
                    else:
                        print(f"  外符合 {station} {year}年第{doy:03d}天：未找到官方真值（AAER 这种情况属正常）")
                if ext_results:
                    paths = plot_external_accuracy(ext_results, out_dir)
                    for p in paths or []:
                        print(f"  外符合图/表 → {p}")
            else:
                print("外符合跳过：未在 dirs 下找到带日期目录的 FLT")
        except Exception as exc:
            import traceback
            print(f"外符合生成失败：{exc}")
            traceback.print_exc()

    # ============== 双解叠加对比（找同站多种解）==============
    if "dual" in plot_keys:
        try:
            # 按站名分组（flt 文件名里含站名：AAER-PPP_sta_DF_Fixed*.flt）
            from collections import defaultdict
            grouped = defaultdict(list)
            # 放宽 glob：除 _Fixed.flt 外还收 _Fixed_GPSonly.flt / _Fixed_Multi.flt
            from glob import glob
            for d in dirs:
                if not os.path.isdir(d):
                    continue
                patterns = ["*_sta_DF_Fixed.flt", "*_sta_DF_Fixed_*.flt",
                            "**/result/*_sta_DF_Fixed.flt", "**/result/*_sta_DF_Fixed_*.flt",
                            "*_sta_DF_Float*.flt", "**/result/*_sta_DF_Float*.flt"]
                for pat in patterns:
                    for fp in glob(os.path.join(d, pat), recursive=("**" in pat)):
                        base = os.path.basename(fp)
                        # 排除备份目录
                        if "/result_bak" in fp.replace("\\", "/"):
                            continue
                        station = base.split("-")[0].split("_")[0][:4]
                        if station and len(station) == 4 and station.isalnum():
                            grouped[station].append(fp)
            # 去重
            for st in list(grouped.keys()):
                seen, uniq = set(), []
                for f in grouped[st]:
                    rp = os.path.realpath(f)
                    if rp not in seen:
                        seen.add(rp)
                        uniq.append(f)
                grouped[st] = uniq
            for st, fps in grouped.items():
                if len(fps) < 2:
                    continue
                # 优先挑“多系统 vs 单 GPS”这对（论文对照实验的核心），否则退化为最短 vs 最长。
                multi = [f for f in fps if any(k in f for k in ("Multi", "multi", "_MULTI", "_GAL", "四系统"))]
                gps = [f for f in fps if any(k in f for k in ("GPSonly", "GPSOnly", "gpsonly", "_GPS", "_G")) and f not in multi]
                pair = None
                if multi and gps:
                    pair = (multi[0], gps[0], "四系统", "单GPS")
                else:
                    fsorted = sorted(fps, key=lambda p: (len(os.path.basename(p)), os.path.basename(p)))
                    pair = (fsorted[0], fsorted[-1])
                    # 自动精简标签
                    la = os.path.basename(fsorted[0]).replace("_sta_DF_Fixed.flt", "").replace(".flt", "")
                    lb = os.path.basename(fsorted[-1]).replace("_sta_DF_Fixed.flt", "").replace(".flt", "")
                    la = (la.split("-")[-1] if "-" in la else st) or "解A"
                    lb = (lb.split("-")[-1] if "-" in lb else st) or "解B"
                    pair = (fsorted[0], fsorted[-1], la, lb)
                fa, fb, la, lb = pair
                if la == lb:
                    la, lb = "解A", "解B"
                p = plot_compare_dual(fa, fb, la, lb, out_dir)
                if p:
                    print(f"  双解对比 {st} ({la} vs {lb}) → {p}")
        except Exception as exc:
            import traceback
            print(f"双解对比生成失败：{exc}")
            traceback.print_exc()

    # 汇总输出
    summary = {}
    for st, r in results.items():
        summary[st] = {k: r[k] for k in ("station", "n_epoch", "lat", "lon", "h",
                                          "conv_h", "rms_e", "rms_n", "rms_u",
                                          "formal_3d", "formal_h",
                                          "fix_rate", "avg_nsat",
                                          "avg_pdop", "avg_sigma0", "avg_ratio")}
    if "json" in plot_keys:
        json_path = os.path.join(out_dir, "ppp_results.json")
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(summary, f, ensure_ascii=False, indent=2)
        print("已保存统计:", json_path)
        print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    # 支持天空图 CLI：python ppp_analysis.py --skyplot <obs> <sp3> <out_dir> [station] [at_hour]
    if len(sys.argv) > 1 and sys.argv[1] == "--skyplot":
        args = sys.argv[2:]
        if len(args) < 3:
            print("用法：--skyplot <obs文件> <sp3文件> <输出目录> [站名] [时刻h]")
            sys.exit(1)
        obs, sp3, out = args[0], args[1], args[2]
        st = args[3] if len(args) > 3 else "?"
        hour = float(args[4]) if len(args) > 4 else 12.0
        os.makedirs(out, exist_ok=True)
        try:
            p, cnt = plot_skyplot(obs, sp3, out_dir=out, at_hour=hour, station=st)
            print("天空图:", p)
            print("按系统可见星:", cnt)
        except Exception as e:
            import traceback
            traceback.print_exc()
    else:
        main()
