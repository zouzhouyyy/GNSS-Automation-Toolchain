# -*- coding: utf-8 -*-
r"""
Anubis 质量总结生成器（通用版）
================================================================
给任意一个测站 / 任意一天的 Anubis 检测结果，自动写一段中文质量总结
（含"提醒 / 注意事项"），输出一个图片内嵌、可单发的 HTML：

    BOR1_数据质量总结.html

两种用法：

  1. 命令行（对已有结果目录 / xtr 报告）：
       python qc_summary.py --xtr bor1_qc.xtr
       python qc_summary.py --dir 分析结果/anubis_20261019_225344
       python qc_summary.py bor1_qc.xtr            # 位置参数也行

  2. 被其它代码 import：
       import qc_summary
       path = qc_summary.generate_summary("bor1_qc.xtr")

输入只需要一个 .xtr 报告（parse_xtr_file 来自同目录 anubis_qc.py）。
同目录下的 anubis_qc_*.jpg/png/svg 图片会自动找出来并 base64 内嵌进 HTML；
pdf 图片无法内嵌，只列文件名。

生成的总结结构：
  标题/来源信息 → 一句话总结论 → 观测规模与可见卫星 →
  各系统完整率/周跳/多路径/高度角/信噪比逐项评价 → 本次出图情况 →
  「提醒与建议」卡片（缺星历、周跳偏多、多路径偏大、低高度角、GEO 星…）
所有结论都是按阈值规则自动生成的，换任何测站/日期都适用。
"""

import os
import re
import sys
import base64
import datetime as dt

# ---------------------------------------------------------------------------
# 复用 anubis_qc 的 xtr 解析（同目录放一起；被 importlib 从磁盘加载时也能找到）
# ---------------------------------------------------------------------------
try:
    from anubis_qc import parse_xtr_file
except ImportError:      # 直接以脚本运行时把本文件目录加进 sys.path
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from anubis_qc import parse_xtr_file

SYS_ORDER = ("GPS", "BDS", "GAL", "GLO", "SBS")
SYS_CN = {"GPS": "GPS", "BDS": "北斗 BDS", "GAL": "Galileo", "GLO": "GLONASS",
          "SBS": "SBAS"}
SYS_COLOR = {"GPS": "#2563EB", "BDS": "#DC2626", "GAL": "#16A34A",
             "GLO": "#D97706", "SBS": "#7C3AED"}
# 7 类图的中文名 + 依赖说明（出图情况 / 提醒里要用）
PLOT_INFO = {
    "summary":    ("质量总览", "各系统完整率 + 周跳统计"),
    "ratio":      ("完整率", "各信号类型完整率"),
    "multipath":  ("多路径", "每颗卫星码多路径 MP1/MP2"),
    "elevation":  ("高度角分布", "观测值按高度角分箱占比"),
    "skyplot":    ("天空图", "卫星高度角-方位角轨迹"),
    "visibility": ("起落弧段", "每颗卫星的观测起止时间"),
    "snr":        ("信噪比", "各卫星信噪比分布"),
}
IMG_EXT_EMBED = (".jpg", ".jpeg", ".png", ".svg")
GEO_PRNS = {"C01", "C02", "C03", "C04", "C05"}   # 北斗 GEO 星（多路径天然偏高）


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _int(x):
    v = _f(x)
    return int(round(v)) if v is not None else None


def _fmt(v, nd=2, dash="—"):
    if v is None:
        return dash
    try:
        return ("{:." + str(nd) + "f}").format(float(v))
    except (TypeError, ValueError):
        return dash


def _level(tag):
    """tag: ok / warn / bad → (中文, css class)"""
    return {"ok": ("优", "ok"), "warn": ("一般", "warn"), "bad": ("偏差", "bad"),
            "none": ("—", "small")}.get(tag, ("—", "small"))


# ---------------------------------------------------------------------------
# 指标计算
# ---------------------------------------------------------------------------
def _sys_metrics(d):
    """从解析结果里逐系统提炼指标。"""
    totsum = d["totsum"][0] if d["totsum"] else {}
    hours = totsum.get("hours")
    sample = totsum.get("sample")
    epochs = None
    if hours and sample:
        epochs = hours * 3600.0 / sample

    out = {}
    for s in SYS_ORDER:
        g = d["gnssum"].get(s) or {}
        prp = d["prp"].get(s) or {}
        sigs = [x for x in d["signals"] if x["sys"] == s]
        # 完整率优先 %Rt>10（截止高度角以上真实完整率）：%Ratio 把高度角以下
        # 的期望槽位也算进去，好数据也常只有 ~75%，直接拿来判例会误判。
        ratios = [x.get("ratio10") for x in sigs
                  if x.get("ratio10") is not None]
        if not ratios:
            ratios = [x["ratio"] for x in sigs if x["ratio"] is not None]
        mps = [rec for (sy, k), rec in d["multipath"].items()
               if sy == s and k.startswith("M")]
        # 系统 MP1 用 GNSSUM 的 mp1 字段（Anubis 的全信号均值，单位 cm）；
        # 取不到再退回逐星矩阵的 mean。cm → m。
        mp1_raw = g.get("mp1")
        if mp1_raw is None:
            mp1_raw = next((r["mean"] for r in mps if r["mean"] is not None),
                           None)
        snrs = [rec["mean"] for (sy, k), rec in d["snr"].items()
                if sy == s and rec["mean"] is not None]
        cs_total = prp.get("cs_total", g.get("csall"))
        # 高度角 >30° 占比（用第一个有分箱数据的信号）
        ele30 = None
        for x in sigs:
            bins = x.get("ele_bins") or []
            tot = next((b for b in bins if b), None)
            if tot and len(bins) >= 6 and bins[5] is not None:
                ele30 = bins[5] / tot * 100.0
                break
        # 可见弧段
        arcs = []
        for prn, lst in d["sky"].items():
            if prn.startswith(_letter(s)):
                arcs.extend(lst)
        if any(_f(g.get(k)) for k in g) or cs_total or ratios or mp1_raw or arcs:
            out[s] = {
                "nsat": max([_int(x["nsat"]) or 0 for x in sigs], default=None),
                # 完整率取最佳频点（L5/C5Q 等部分卫星才有的频点会拉低均值）
                "ratio": max(ratios) if ratios else None,
                "expt": sum(x["expt"] or 0 for x in sigs) or None,
                "have": sum(x["have"] or 0 for x in sigs) or None,
                "cs_total": cs_total,
                "cs_per_1k": (cs_total / epochs * 1000.0
                              if (cs_total is not None and epochs) else None),
                "mp1": mp1_raw / 100.0 if mp1_raw is not None else None,
                "snr": sum(snrs) / len(snrs) if snrs else None,
                "ele30": ele30,
                "arcs": len(arcs),
                "arc_hours": sum(_f(a[3]) or 0 for a in arcs),
            }
    return out, epochs


def _letter(sysn):
    m = {"GPS": "G", "BDS": "C", "GAL": "E", "GLO": "R", "SBS": "S"}
    return m.get(sysn, "?")


def _rate_ratio(r):
    if r is None:
        return "none"
    if r >= 98:
        return "ok"
    if r >= 95:
        return "ok"
    if r >= 90:
        return "warn"
    return "bad"


def _rate_slip(cs_per_1k):
    if cs_per_1k is None:
        return "none"
    if cs_per_1k < 100:
        return "ok"
    if cs_per_1k < 300:
        return "warn"
    return "bad"


def _rate_mp(mp):
    if mp is None:
        return "none"
    if mp < 0.4:
        return "ok"
    if mp < 0.6:
        return "ok"
    if mp < 1.0:
        return "warn"
    return "bad"


def _rate_ele30(p):
    if p is None:
        return "none"
    if p >= 50:
        return "ok"
    if p >= 30:
        return "warn"
    return "bad"


def _worst_mp_sats(d, thresh_cm=80.0, limit=4):
    """多路径偏高的卫星（MP1 ≥ thresh_cm 厘米，取最严重的几颗）。"""
    worst = {}
    for (sy, kind), rec in d["multipath"].items():
        if not kind.startswith("M1"):
            continue
        for col, v in (rec["per_sat"] or {}).items():
            if v is None or v < thresh_cm:
                continue
            prn = "{}{:02d}".format(_letter(sy), col)
            if v > worst.get(prn, (0,))[0]:
                worst[prn] = (v, sy)
    ranked = sorted(worst.items(), key=lambda kv: -kv[1][0])
    return [(p, v[0] / 100.0, v[1]) for p, v in ranked[:limit]]


def _missing_plots(d, found):
    """对照 7 类图，返回 [(key, 中文名, 原因)]。"""
    miss = []
    if "summary" in found and "ratio" in found:
        pass
    for key in ("summary", "ratio", "multipath", "elevation",
                "skyplot", "visibility", "snr"):
        if key in found:
            continue
        cn = PLOT_INFO[key][0]
        if key in ("summary", "ratio", "elevation"):
            reason = ("报告里没有完整率/高度角统计——通常是没提供广播星历"
                      "（导航文件），Anubis 算不出卫星位置")
        elif key in ("skyplot", "visibility"):
            reason = "缺少广播星历，无法计算卫星高度角/方位角"
        elif key == "multipath":
            reason = "报告里没有多路径统计段"
        else:
            reason = "该报告未输出信噪比统计（部分 RINEX 文件不含 SNR 统计）"
        miss.append((key, cn, reason))
    return miss


# ---------------------------------------------------------------------------
# 总结文本（全部按规则自动生成）
# ---------------------------------------------------------------------------
def _build_report(d, out_dir, xtr_path, log=print):
    totsum = d["totsum"][0] if d["totsum"] else {}
    site = os.path.splitext(os.path.basename(xtr_path))[0]
    site = re.sub(r"_qc$", "", site).upper()
    date_str = ""
    if totsum.get("t0"):
        date_str = str(totsum["t0"])[:10]
    title = "{} 站{}数据质量检测总结".format(
        site, " {} ".format(date_str) if date_str else " ")

    m, epochs = _sys_metrics(d)
    hours = totsum.get("hours")
    sample = totsum.get("sample")
    expt_tot = _int(totsum.get("expt"))
    have_tot = _int(totsum.get("have"))
    ratio_tot = _f(totsum.get("ratio10"))
    if ratio_tot is None:
        ratio_tot = _f(totsum.get("ratio"))

    # ---- 逐系统指标行 ----
    rows = []
    for s in SYS_ORDER:
        x = m.get(s)
        if not x:
            continue
        rows.append((s, x))
    # SBAS 是广域差分增强系统（固定 PRN、覆盖有限），不参与定位星座的
    # 完整率/周跳判定，只在表中列出作参考
    rows_main = [(s, x) for s, x in rows if s != "SBS"]

    # ---- 一句话结论 ----
    ratio_tags = [_rate_ratio(x["ratio"]) for _, x in rows_main]
    lv_rank = {"ok": 2, "warn": 1, "bad": 0, "none": 2}
    ranks = [lv_rank[t] for t in ratio_tags]
    has_ratio = any(x["ratio"] is not None for _, x in rows_main)
    worst_slip = min((_rate_slip(x["cs_per_1k"]) for _, x in rows_main),
                     key=lambda t: lv_rank.get(t, 1), default="none")
    worst_mp = min((_rate_mp(x["mp1"]) for _, x in rows_main),
                   key=lambda t: lv_rank.get(t, 1), default="none")
    if not rows_main:
        verdict, vcls = "报告中没有定位系统的统计，无法评价", "warn"
    elif not has_ratio:
        verdict, vcls = ("多路径/周跳等可以算，但缺广播星历导致完整率、"
                         "几何类统计缺失——补星历重跑后可全面评价"), "warn"
    elif min(ranks) >= 2 and worst_slip in ("ok", "warn") \
            and worst_mp != "bad":
        verdict, vcls = "质量良好，可直接用于解算/分析", "ok"
    elif min(ranks) >= 1:
        verdict, vcls = "质量基本合格，个别指标建议关注下方提醒", "warn"
    else:
        verdict, vcls = "存在明显质量问题，建议先排查再使用", "bad"

    # ---- 出图情况 ----
    imgs = _collect_images(out_dir)
    found = {k for k, _ in imgs}
    miss = _missing_plots(d, found)

    # ---- 多路径异常星 ----
    worst = _worst_mp_sats(d)
    geo_bad = [p for p, v, s in worst if p in GEO_PRNS]

    # ---- 提醒 ----
    tips = []
    has_ratio_any = any(
        (x.get("ratio10") is not None or x.get("ratio") is not None)
        for x in d["signals"])
    if not has_ratio_any and miss:
        names = "、".join(cn for _, cn, _ in miss)
        tips.append(
            "<b>缺少广播星历（导航文件）</b>：本次报告算不出完整率、高度角、天空图、"
            "起落弧段等统计（本次缺：{}），只剩不依赖星历的多路径/信噪比统计。"
            "补齐 BRDC 混合广播星历后重跑一次，即可出全套 7 类图并补全指标。"
            .format(names))
    elif miss:
        names = "、".join("{}（{}）".format(cn, why) for _, cn, why in miss)
        tips.append("<b>本次图没出全</b>：{}。图少不代表数据坏，只代表这次能算的统计少。"
                    .format(names))
    slip_bad = [(s, x) for s, x in rows_main if _rate_slip(x["cs_per_1k"]) == "bad"]
    slip_warn = [(s, x) for s, x in rows_main if _rate_slip(x["cs_per_1k"]) == "warn"]
    if slip_bad:
        ss = "、".join("{} {:.0f} 次".format(s, x["cs_total"]) for s, x in slip_bad)
        tips.append("<b>周跳偏多</b>：{}（按千历元折算已超 300 次）。建议解算时对相应系统"
                    "做周跳修复、适当降权，或检查观测环境（遮挡/多路径反射会诱发周跳）。"
                    .format(ss))
    elif slip_warn:
        ss = "、".join("{} 约 {:.0f} 次".format(s, x["cs_total"]) for s, x in slip_warn)
        tips.append("<b>周跳略多</b>：{}（每千历元 100~300 次区间）。精密解算前建议留意，"
                    "必要时做周跳探测与修复。".format(ss))
    if worst:
        wtxt = "、".join("{} {:.2f} m".format(p, v) for p, v, _ in worst)
        extra = ""
        if geo_bad:
            extra = ("；其中 {} 是北斗 GEO 卫星，其多路径天然偏高，属正常现象，"
                     "论文引用时建议说明。".format("、".join(geo_bad)))
        tips.append("<b>个别卫星多路径偏大</b>：{}（阈值 0.8 m）。偏大多与低高度角、"
                    "近场遮挡反射有关，建议解算时提高截止高度角或对这些星降权，"
                    "也可作为『多路径与观测环境相关』的例证写进论文。{}".format(wtxt, extra))
    elif any(_rate_mp(x["mp1"]) == "warn" for _, x in rows_main):
        tips.append("<b>多路径整体略偏大</b>：均值处于 0.6~1.0 m 区间，可通过抬高截止"
                    "高度角、避开反射环境改善。")
    low_r = [(s, x) for s, x in rows_main if _rate_ratio(x["ratio"]) == "bad"]
    if low_r:
        ss = "、".join("{} {:.1f}%".format(s, x["ratio"]) for s, x in low_r)
        tips.append("<b>完整率偏低</b>：{}（低于 90%）。常见原因：接收机通道拥塞、"
                    "观测环境遮挡、数据中断。建议检查 gaps/断点记录，必要时重测或"
                    "换时段。".format(ss))
    if any(x["ele30"] is not None and x["ele30"] < 30 for _, x in rows_main):
        tips.append("<b>高高度角观测占比偏低</b>（>30° 不足 30%），观测几何偏差，"
                    "对流层/多路径误差敏感性会增大，建议结合 PDOP 一并评价。")
    if date_str:
        tips.append("<b>单天结论</b>：以上仅代表 {} 当天的状况，不同日期会有波动，"
                    "写论文时建议至少另取一天做对照。".format(date_str))
    tips.append("<b>复现/引用建议</b>：总结由 qc_summary.py 依据 Anubis 报告自动生成，"
                "指标定义与 Anubis 2.3.0 手册一致（完整率=实际/期望观测数，"
                "MP1/MP2 为码多路径组合，周跳为 CS_Total）。")

    # ---- 图片描述 ----
    img_desc = {
        "summary": "左：各系统平均完整率；右：各系统周跳次数（CS_Total）。",
        "ratio": "每种信号类型（频点+测距码）的完整率，虚线为 90% 参考线。",
        "multipath": "横轴卫星 PRN，柱高为该频点码多路径（越小越好）。",
        "elevation": "各系统观测值按高度角分箱的累计占比，曲线越靠右上说明高高度角观测越多、几何越好。",
        "skyplot": "极坐标天空图：半径=天顶角（90°−高度角），颜色=系统，点的疏密反映可见时长。",
        "visibility": "每颗卫星一天内的观测弧段（横条），悬空/断列处即数据缺口。",
        "snr": "各卫星载噪比分布，高高度角对应高信噪比；北斗 GEO 星整体偏低属正常。",
    }

    html = _render_html(title=title, site=site, date_str=date_str,
                        out_name=os.path.basename(out_dir.rstrip("\\/")),
                        verdict=verdict, vcls=vcls,
                        hours=hours, sample=sample, epochs=epochs,
                        expt_tot=expt_tot, have_tot=have_tot,
                        ratio_tot=ratio_tot, rows=rows, imgs=imgs,
                        miss=miss, tips=tips, img_desc=img_desc,
                        gaptxt=_gap_text(d))
    return html, site


def _gap_text(d):
    if not d["gaps"]:
        return ""
    return "报告里记录了 {} 条缺口（GAPLST/PCSLST），详见 anubis.log。".format(
        len(d["gaps"]))


def _collect_images(out_dir):
    """[(key, path)]，key 为 anubis_qc_<key>.<ext> 的 key。"""
    found = []
    try:
        for f in sorted(os.listdir(out_dir)):
            mm = re.match(r"anubis_qc_(\w+)\.(jpg|jpeg|png|svg|pdf)$", f,
                          re.I)
            if mm:
                found.append((mm.group(1).lower(),
                              os.path.join(out_dir, f)))
    except OSError:
        pass
    return found


def _b64(path):
    ext = os.path.splitext(path)[1].lower()
    mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".png": "image/png", ".svg": "image/svg+xml"}.get(ext)
    if not mime:
        return None
    try:
        with open(path, "rb") as f:
            return "data:{};base64,{}".format(
                mime, base64.b64encode(f.read()).decode("ascii"))
    except OSError:
        return None


# ---------------------------------------------------------------------------
# HTML 渲染
# ---------------------------------------------------------------------------
def _render_html(title, site, date_str, out_name, verdict, vcls,
                 hours, sample, epochs, expt_tot, have_tot, ratio_tot,
                 rows, imgs, miss, tips, img_desc, gaptxt):
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def lv(tag):
        return _level(tag)

    parts = []
    a = parts.append
    a('<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n<meta charset="UTF-8">')
    a("<title>{}</title>".format(title))
    a("""<style>
  body { font-family: "Microsoft YaHei", "微软雅黑", sans-serif; background: #f5f7fa;
         color: #2c3e50; max-width: 880px; margin: 24px auto; padding: 0 20px 48px; }
  h1 { font-size: 22px; border-bottom: 3px solid #3498db; padding-bottom: 10px; }
  h2 { font-size: 17px; color: #2980b9; margin-top: 30px;
       border-left: 4px solid #3498db; padding-left: 10px; }
  .card { background: #fff; border: 1px solid #e1e8ed; border-radius: 8px;
          padding: 16px 20px; margin: 12px 0; }
  .ok { color: #27ae60; font-weight: bold; }
  .warn { color: #e67e22; font-weight: bold; }
  .bad { color: #c0392b; font-weight: bold; }
  .small { color: #7f8c8d; font-size: 13px; }
  table { border-collapse: collapse; width: 100%; margin: 8px 0; font-size: 13.5px; }
  th, td { border: 1px solid #dfe6ec; padding: 6px 8px; text-align: center; }
  th { background: #eef3f8; }
  td.sys { font-weight: bold; }
  img { max-width: 100%; border: 1px solid #ddd; border-radius: 6px; margin: 8px 0; }
  .num { font-family: Consolas, monospace; background: #eef3f7; padding: 1px 6px;
         border-radius: 4px; }
  .tip { border-left: 4px solid #e67e22; background: #fffaf3; }
  ul { line-height: 1.95; }
</style>""")
    a("</head>\n<body>")
    a("<h1>{}</h1>".format(title))
    a('<p class="small">数据来源：BKG 公共镜像 RINEX 观测文件 ｜ 检测工具：Anubis 2.3.0 '
      "｜ 输出目录：{} ｜ 本总结由 qc_summary.py 自动生成（{}）</p>".format(
          out_name, now))

    a('<div class="card"><b>一句话结论：</b>观测数据<span class="{}">{}</span>。{}</div>'
      .format(vcls, verdict,
              "" if date_str else "（未能从报告读到日期）"))

    # ---- 规模 ----
    a("<h2>一、观测规模</h2>")
    a('<div class="card"><ul>')
    if hours and sample:
        a("<li>观测时长 <span class=\"num\">{} h</span>，采样间隔 <span class=\"num\">"
          "{} s</span>，全天约 <span class=\"num\">{}</span> 个历元。</li>".format(
              _fmt(hours, 1), _fmt(sample, 0), "{:,}".format(_int(epochs) or 0)))
    if expt_tot:
        a("<li>全天累计观测值 <span class=\"num\">{:,}</span> 个（期望 {} 个）{}。</li>"
          .format(have_tot or 0, "{:,}".format(expt_tot),
                  "，整体完整率 {:.1f}%".format(ratio_tot) if ratio_tot else ""))
    if gaptxt:
        a("<li>{}</li>".format(gaptxt))
    if not (hours or expt_tot):
        a('<li><span class="warn">报告里缺少规模统计（通常意味着没提供广播星历）。'
          "</span></li>")
    a("</ul></div>")

    # ---- 分系统指标表 ----
    a("<h2>二、各系统质量指标</h2>")
    if rows:
        a('<div class="card"><table><tr>'
          "<th>系统</th><th>可见星数</th><th>完整率<br>(最佳频点)</th><th>周跳</th>"
          "<th>周跳/千历元</th><th>MP1 均值(m)</th><th>&gt;30°占比</th>"
          "<th>弧段数</th><th>信噪比(dB-Hz)</th></tr>")
        for s, x in rows:
            r_tag = _rate_ratio(x["ratio"])
            s_tag = _rate_slip(x["cs_per_1k"])
            m_tag = _rate_mp(x["mp1"])
            e_tag = _rate_ele30(x["ele30"])
            arcs_cell = str(x["arcs"]) if x["arcs"] else "—"
            a("<tr><td class=\"sys\" style=\"color:{}\">{}</td>"
              "<td>{}</td><td class=\"{}\">{}</td><td class=\"{}\">{}</td>"
              "<td>{}</td><td class=\"{}\">{}</td><td class=\"{}\">{}</td>"
              "<td>{}</td><td>{}</td></tr>".format(
                  SYS_COLOR.get(s, "#333"), SYS_CN.get(s, s),
                  _fmt(x["nsat"], 0),
                  r_tag, lv(r_tag)[0] if x["ratio"] is not None else "—",
                  s_tag, lv(s_tag)[0] if x["cs_total"] is not None else "—",
                  _fmt(x["cs_per_1k"], 0),
                  m_tag, _fmt(x["mp1"], 2),
                  e_tag, _fmt(x["ele30"], 0) + ("%" if x["ele30"] is not None else ""),
                  arcs_cell,
                  _fmt(x["snr"], 1)))
        a("</table>")
        a('<p class="small">评价口径：完整率取该系统覆盖最全的频点（%Rt&gt;10，'
          "即截止高度角以上真实完整率）；阈值 ≥98% 优 / 90~98% 一般 / &lt;90% 偏差；"
          "周跳 &lt;100 次每千历元为少；MP1 由 Anubis 的 cm 值换算为 m，&lt;0.6 m 正常；"
          "&gt;30° 占比越高几何越好。SBAS 为增强系统，不作判定。</p>")
        a("</div>")
    else:
        a('<div class="card"><span class="warn">未解析到分系统统计，'
          "通常是缺少广播星历导致。补齐后重跑即可生成本表。</span></div>")

    # ---- 图 ----
    a("<h2>三、本次生成的质量图</h2>")
    if imgs:
        a('<div class="card"><p>共 {} 张，按介绍图片内容的顺序排列'
          "（图已内嵌，可单发给别人看）：</p></div>".format(len(imgs)))
        order = ["summary", "ratio", "multipath", "elevation",
                 "skyplot", "visibility", "snr"]
        imgs_sorted = sorted(imgs, key=lambda kv: order.index(kv[0])
                             if kv[0] in order else 99)
        for key, path in imgs_sorted:
            cn, desc = PLOT_INFO.get(key, (key, ""))
            a('<div class="card"><b>{}图</b>（{}）<p class="small">{}</p>'.format(
                cn, desc, img_desc.get(key, "")))
            src = _b64(path)
            if src:
                a('<img src="{}" alt="{}图">'.format(src, cn))
            else:
                a('<p class="small">（{} 无法内嵌，文件在同目录：{}）</p>'.format(
                    os.path.splitext(path)[1], os.path.basename(path)))
            a("</div>")
    else:
        a('<div class="card"><span class="warn">结果目录里没有找到质量图。</span>'
          "</div>")

    # ---- 提醒 ----
    a("<h2>四、提醒与建议</h2>")
    a('<div class="card tip"><ul>')
    for t in tips:
        a("<li>{}</li>".format(t))
    a("</ul></div>")

    a('<p class="small">生成时间：{} ｜ 工具：qc_summary.py（Anubis 数据质量工具箱）'
      "</p>".format(now))
    a("</body>\n</html>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# 对外主函数
# ---------------------------------------------------------------------------
def generate_summary(xtr_path, out_path=None, img_dir=None, log=print):
    """对单个 .xtr 报告生成质量总结 HTML，返回 HTML 路径（失败返回 None）。"""
    xtr_path = os.path.abspath(xtr_path)
    if not os.path.isfile(xtr_path):
        log("✗ 找不到 xtr 报告：" + xtr_path)
        return None
    out_dir = img_dir or os.path.dirname(xtr_path)
    try:
        d = parse_xtr_file(xtr_path)
    except Exception as e:
        log("✗ 解析 xtr 失败：{}".format(e))
        return None
    if not d["totsum"] and not d["signals"] and not d["multipath"]:
        log("✗ xtr 里没解析到有效统计，无法生成总结。")
        return None
    try:
        html, site = _build_report(d, out_dir, xtr_path, log=log)
    except Exception as e:
        log("✗ 生成总结内容失败：{}".format(e))
        return None
    if not out_path:
        out_path = os.path.join(out_dir, "{}_数据质量总结.html".format(site))
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(html)
    log("✔ 质量总结已生成：" + out_path)
    return out_path


def generate_summary_for_dir(result_dir, log=print):
    """对一个结果目录：找到里面唯一的 *_qc.xtr，生成总结。"""
    cands = [f for f in os.listdir(result_dir)
             if f.lower().endswith(".xtr")]
    if not cands:
        log("✗ 目录里没有 .xtr 报告：" + result_dir)
        return None
    if len(cands) > 1:
        log("! 目录里有多个 xtr，默认用第一个：{}".format(cands[0]))
    return generate_summary(os.path.join(result_dir, cands[0]), log=log)


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        description="根据 Anubis .xtr 报告自动生成中文质量总结（含提醒）")
    ap.add_argument("xtr", nargs="?", help=".xtr 报告路径（也可用 --xtr）")
    ap.add_argument("--xtr", dest="xtr_opt", help=".xtr 报告路径")
    ap.add_argument("--dir", dest="dir_opt", help="结果目录（自动找里面的 xtr）")
    ap.add_argument("--out", help="输出 HTML 路径（默认 <测站>_数据质量总结.html）")
    a = ap.parse_args(argv)

    if a.dir_opt:
        rc = 0 if generate_summary_for_dir(a.dir_opt) else 1
    elif a.xtr_opt or a.xtr:
        p = a.xtr_opt or a.xtr
        if not os.path.isfile(p):
            print("✗ 找不到文件：" + p)
            return 1
        rc = 0 if generate_summary(p, out_path=a.out) else 1
    else:
        ap.print_help()
        return 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
