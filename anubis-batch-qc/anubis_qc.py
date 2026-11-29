# -*- coding: utf-8 -*-
r"""
Anubis 数据质量检测核心（配置生成 + 运行 + xtr 解析 + 出图）
================================================================
把 G-Nut/Anubis 命令行质量检测包成一条龙：

  1. 自动从观测文件 RINEX 头读 测站名 / 起止时间 / 采样间隔
  2. 生成 Anubis 配置 xml（相当于"复制模板改正时间测站"，但自动做）
  3. 调 Anubis.exe 跑质量检测，得到 .xtr 报告
  4. 解析 .xtr，出一张质量总览 CSV + 一组图：
       数据完整率 / 每颗星多路径 / 高度角分布 / 天空图 /
       各系统周跳统计 / 卫星起落弧段 / 信噪比
  5. 图片格式可选 png / jpg / svg / pdf

纯 Python（只依赖 matplotlib），既能在命令行独立跑：
    python anubis_qc.py --obs acre2010.25o --nav BRDC...rnx --exe Anubis.exe
也能被 GUI 启动器 import 进来同进程调用：
    anubis_qc.run_all(obs=..., nav=..., exe=..., out=..., fmt="jpg", log=print)

xtr 解析覆盖的段落（Anubis 2.3 实测格式）：
  TOTSUM / GNSSUM / GNSxxx(完整率+高度角分箱) / GNSMxx(多路径) /
  GNSSxx(信噪比) / GNSELE+GNSAZI(逐历元高度角方位角→天空图) /
  GNSPRP(周跳) / SKYxxx(卫星起落) / GAPLST(缺口) / GNSSLP / POSGNS
  没有的段落自动跳过，不影响其它图。
"""

import os
import re
import csv
import sys
import math
import shutil
import tempfile
import threading
import subprocess
import datetime as dt

# Windows：子进程不弹黑色控制台窗口（PyInstaller windowed 打包后尤其明显）
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

# ---------------------------------------------------------------------------
# Anubis.exe 共享缓存：批量检测时每个任务都要在 ASCII 临时目录里放一份 exe，
# 逐站 copy2 一个 4MB 文件纯属浪费（1000 站 = 4GB 无效写入）。
# 这里按 (路径, mtime, size) 拷一次到 %TEMP%\anubis_shared_<hash>\ 下永久复用，
# 多线程首次并发拷贝用锁 + 原子 rename 保证不半拷。
# ---------------------------------------------------------------------------
_SHARED_EXE_LOCK = threading.Lock()
_SHARED_EXE_CACHE = {}


def _shared_exe_copy(exe):
    """返回 exe 的 ASCII 共享副本路径（本进程内只实际拷贝一次）。"""
    try:
        exe_abs = os.path.abspath(exe)
        st = os.stat(exe_abs)
        key = (exe_abs, st.st_mtime, st.st_size)
    except Exception:
        return None
    with _SHARED_EXE_LOCK:
        hit = _SHARED_EXE_CACHE.get(key)
        if hit and os.path.isfile(hit):
            return hit
        base = next((c for c in (tempfile.gettempdir(),
                                 os.path.join(os.environ.get(
                                     "SystemRoot", r"C:\Windows"), "Temp"),
                                 r"C:\ProgramData")
                     if _is_ascii_path(c) and os.path.isdir(c)), None)
        if base is None:
            return None
        import hashlib
        tag = hashlib.md5("{}|{}|{}".format(*key).encode(
            "utf-8", "replace")).hexdigest()[:12]
        dest_dir = os.path.join(base, "anubis_shared_" + tag)
        dest = os.path.join(dest_dir, "Anubis.exe")
        try:
            os.makedirs(dest_dir, exist_ok=True)
            if not os.path.isfile(dest) or os.path.getsize(dest) != key[2]:
                tmp = dest + ".%d.tmp" % os.getpid()
                shutil.copy2(exe_abs, tmp)
                os.replace(tmp, dest)      # 原子生效，别的线程只会看到完整文件
            _SHARED_EXE_CACHE[key] = dest
            return dest
        except Exception:
            return None


def _is_ascii_path(s):
    try:
        s.encode("ascii")
        return True
    except (UnicodeEncodeError, AttributeError):
        return False

# ---------------------------------------------------------------------------
# 出图公共设置：中文字体 + 减号正常显示
# ---------------------------------------------------------------------------
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

# 各系统的固定配色（GNSS 常用惯例：GPS 蓝 / BDS 红 / GAL 绿 / GLO 橙 / SBS 紫）
SYS_COLOR = {"GPS": "#2563EB", "BDS": "#DC2626", "GAL": "#16A34A",
             "GLO": "#D97706", "SBS": "#7C3AED"}
SYS_LETTER = {"GPS": "G", "GAL": "E", "GLO": "R", "BDS": "C", "SBS": "S"}
NCOL = 46          # x01..x46 列数（Anubis 默认 col_sat=46）


# ---------------------------------------------------------------------------
# RINEX 头读取：测站名 / 起止时间 / 采样间隔
# ---------------------------------------------------------------------------
_NUM6 = re.compile(r"^\s*(\d{4})\s+(\d{1,2})\s+(\d{1,2})\s+"
                   r"(\d{1,2})\s+(\d{1,2})\s+([\d.]+)")


def _hdr_time(line):
    m = _NUM6.match(line)
    if not m:
        return None
    y, mo, d, h, mi, s = m.groups()
    try:
        return dt.datetime(int(y), int(mo), int(d), int(h), int(mi), int(float(s)))
    except ValueError:
        return None


def read_obs_header(obs):
    """从 RINEX 2/3 头里抠 MARKER NAME / TIME OF FIRST(LAST) OBS / INTERVAL。

    注意：不能只读前 N 行——gfzrnx 合并出来的多系统文件光 SYS / PHASE SHIFT
    记录就能有几百行（实测 GRAZ 307 行、POTS 552 行才到 TIME OF FIRST OBS），
    必须扫到 END OF HEADER 为止。给个 20000 行上限只是防缺 END OF HEADER 的
    残卷把整个文件读完。
    """
    info = {"site": None, "t0": None, "t1": None, "interval": None}
    with open(obs, "r", encoding="latin-1", errors="replace") as f:
        for _ in range(20000):
            line = f.readline()
            if not line:
                break
            if "MARKER NAME" in line:
                name = line[:4].strip() or line[:8].strip()
                if name:
                    info["site"] = name.upper()
            elif "TIME OF FIRST OBS" in line:
                info["t0"] = _hdr_time(line)
            elif "TIME OF LAST OBS" in line:
                info["t1"] = _hdr_time(line)
            elif "INTERVAL" in line:
                try:
                    info["interval"] = float(line.split()[0])
                except (ValueError, IndexError):
                    pass
            elif "END OF HEADER" in line:
                break
    return info


# ---------------------------------------------------------------------------
# 配置生成（相当于手工"复制模板改时间测站"的自动化版）
# ---------------------------------------------------------------------------
CONFIG_TEMPLATE = """<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>
<!DOCTYPE config>

<config>
 <gen>
   <beg> &quot;{beg}&quot; </beg>
   <end> &quot;{end}&quot; </end>
   <sys> {sys} </sys>
   <int> {interval} </int>
   <rec> {site} </rec>
 </gen>

 <inputs chk_nav="{chk_nav}">
  <rinexo> {rinexo} </rinexo>
{rinexn_line}
 </inputs>

 <qc
   sec_sum="9"
   sec_hdr="1"
   sec_est="3"
   sec_obs="1"
   sec_gap="3"
   sec_bnd="1"
   sec_pre="9"
   sec_ele="1"
   sec_mpx="9"
   sec_snr="9"
   int_stp="{int_stp}"
   int_gap="{int_gap}"
   int_pcs="1800"
   mpx_nep="20"
   mpx_lim="3.0"
   col_sat="46"
   ele_cut="{ele_cut}"
   pos_kin="false"
 />

 <outputs append="0" verb="1" >
   <xtr> {xtr} </xtr>
   <log> {logf} </log>
 </outputs>

</config>
"""


def build_config(path, beg, end, site, interval, syss, ele_cut,
                 rinexo, rinexn, xtr, logf, int_stp=1200, int_gap=600):
    """按模板生成 Anubis 配置 xml。rinexn 传 None 则不写导航文件行。"""
    rinexn_line = ("" if not rinexn else
                   "  <rinexn> {} </rinexn>\n".format(rinexn).rstrip("\n"))
    # 上面写法会把缩进弄丢，直接拼接更稳
    if rinexn:
        rinexn_line = "  <rinexn> {} </rinexn>".format(rinexn)
    else:
        rinexn_line = ""
    txt = CONFIG_TEMPLATE.format(
        beg=beg, end=end, sys=syss, interval=interval, site=site,
        chk_nav="true" if rinexn else "false",
        rinexo=rinexo, rinexn_line=rinexn_line,
        xtr=xtr, logf=logf, int_stp=int_stp, int_gap=int_gap, ele_cut=ele_cut)
    with open(path, "w", encoding="utf-8") as f:
        f.write(txt)
    return path


# ---------------------------------------------------------------------------
# xtr 解析
# ---------------------------------------------------------------------------
def _f(v):
    """'-' / '' / 非数字 → None"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_xtr_file(xtr_path):
    """（主入口）解析 .xtr，逻辑与 parse_xtr 相同但矩阵行处理更可靠。"""
    d = {"totsum": [], "gnssum": {}, "signals": [], "multipath": {}, "snr": {},
         "eleazi": {}, "prp": {}, "sky": {}, "gaps": []}

    def feed_matrix(sysn, kind, tstamp, toks):
        """toks[0]=mean（若为数值），其后 x01..x46。"""
        per = {}
        mean = None
        if len(toks) > NCOL:            # 46 列卫星数据之外多出的第一个就是 mean
            mean = _f(toks[0])
            toks = toks[1:]
        for i, x in enumerate(toks[:NCOL]):
            fv = _f(x)
            if fv is not None:
                per[i + 1] = fv
        return mean, per

    with open(xtr_path, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.rstrip("\r\n")
            if not line or line.startswith("#"):
                continue
            t = line.split()
            tag = t[0]

            if tag == "=TOTSUM":
                v = t[1:]
                if len(v) >= 11:
                    d["totsum"].append({
                        "t0": " ".join(v[0:2]), "t1": " ".join(v[2:4]),
                        "hours": _f(v[4]), "sample": _f(v[5]), "min_ele": _f(v[6]),
                        "expt": _f(v[7]), "have": _f(v[8]), "ratio": _f(v[9]),
                        "slips": _f(v[10])})
                    # %Rt>10 = 截止高度角以上的真实完整率（Hav>10/Exp>10），
                    # 比 %Ratio（含高度角以下期望槽位，好数据也仅 ~75%）更能反映质量
                    if len(v) >= 15:
                        d["totsum"][-1].update(
                            exp10=_f(v[12]), have10=_f(v[13]),
                            ratio10=_f(v[14]))
                continue

            if tag[1:4] in SYS_LETTER and tag.endswith("SUM"):
                s = tag[1:4]
                keys = ["expep", "havep", "usep", "xcoep", "xphep", "xcosv",
                        "xphsv", "csall", "csepo", "cssat", "cssig", "nslp",
                        "njmp", "ngap", "npcs", "mp1", "mp2", "mp3", "mpx",
                        "mp5", "mp6", "mp7", "mp8"]
                rec = {k: x for k, x in zip(keys, (_f(x) for x in t[3:]))
                       if x is not None}
                d["gnssum"][s] = rec
                continue

            if tag.startswith("=SKY") and len(tag) > 4:
                prn = tag[4:]
                if len(t) >= 5:
                    d["sky"].setdefault(prn, []).append(
                        (" ".join(t[1:3]), " ".join(t[3:5]), _f(t[4]),
                         _f(t[5]) if len(t) > 5 else None))
                continue

            if tag in ("=GAPLST", "=PCSLST"):
                d["gaps"].append(" ".join(t[1:]))
                continue

            # Anubis 2.3.0 xtr 数据段的真实 tag 形态（RINEX2/3 混排）：
            #   完整率统计 =GPSL1(2位) / =GPSC1C(3位) / =BDSS2I   16+1 列数值
            #   多路径矩阵 =GPSMP2 / =GPSM2L / =GLOMP1             mean+46 列（约47个数值）
            #   信噪比矩阵 =GPSSS1 / =GPSS1C                       同上
            #   高度角方位 =GPSELE / GPSAZI（数据行不带等号）
            # 注意 S1C 这种名字完整率统计和信噪比矩阵都可能出现，靠"数值列数"裁决。
            m2 = re.match(r"^=?([A-Z]{3})(ELE|AZI)$", tag)
            mm = re.match(r"^=?([A-Z]{3})(M[P]?\d[A-Z]?|S[S]?\d[A-Z]?|[A-Z]\d[A-Z]?)$", tag)
            if mm:
                sysn, name = mm.groups()
                if sysn not in SYS_LETTER:
                    continue
                nums = [_f(x) for x in t[3:]]
                nn = len(t) - 3      # 总列数（含 '-' 占位），矩阵段恒为 1+46
                if nn >= 40:
                    # 矩阵段：第一个数是 mean，其后 x01..x46 为各卫星值
                    per = {}
                    for i, x in enumerate(nums[1:1 + NCOL]):
                        if x is not None:
                            per[i + 1] = x
                    slot = d["snr"] if name.startswith("S") else d["multipath"]
                    slot[(sysn, name)] = {"mean": nums[0], "per_sat": per}
                elif 16 <= nn <= 24:
                    v = [_f(x) for x in t[3:]]
                    d["signals"].append({
                        "sys": sysn, "sig": name, "code": name[0],
                        "nsat": v[0], "expt": v[1], "have": v[2],
                        "ratio": v[3], "ratio10": v[6],
                        "ele_bins": v[8:16],      # Ele>0..Ele>70
                        "time": " ".join(t[1:3])})
                continue

            if m2:
                sysn, kind = m2.groups()          # ELE / AZI
                tstamp = " ".join(t[1:3])
                try:
                    tt = dt.datetime.strptime(tstamp, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    tt = tstamp
                slot = d["eleazi"].setdefault(sysn, {"el": {}, "az": {}})
                key = "el" if kind == "ELE" else "az"
                for i, x in enumerate(t[3:3 + NCOL]):
                    fv = _f(x)
                    if fv is not None:
                        slot[key].setdefault(i + 1, []).append((tt, fv))
                continue

            if tag[1:4] in SYS_LETTER and tag[4:7] == "PRP":
                v = [_f(x) for x in t[3:8]]
                if len(v) == 5 and all(x is not None for x in v):
                    d["prp"][tag[1:4]] = {
                        "cs_total": v[0], "cs_slip": v[1], "cs_epoch": v[2],
                        "cs_satell": v[3], "cs_signal": v[4]}
                continue
    return d


def prn_name(sysn, col):
    """列号 → 卫星名，如 GPS 列 3 → G03。"""
    return "{}{:02d}".format(SYS_LETTER.get(sysn, "?"), col)


# ---------------------------------------------------------------------------
# 汇总 CSV
# ---------------------------------------------------------------------------
def write_summary_csv(d, path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["系统", "观测卫星数(最大)", "期望观测数", "实际观测数",
                    "完整率%(最佳频点)", "周跳总数",
                    "MP1均值(cm)", "MP2均值(cm)"])
        for row in d["totsum"]:
            w.writerow(["全部", "", row["expt"], row["have"],
                        row.get("ratio10", row["ratio"]),
                        row["slips"], "", ""])
        for s in ("GPS", "BDS", "GAL", "GLO"):
            g = d["gnssum"].get(s)
            if not g:
                continue
            sigs = [x for x in d["signals"] if x["sys"] == s]
            nsat = max((x["nsat"] or 0) for x in sigs) if sigs else ""
            expt = sum(x["expt"] or 0 for x in sigs) or ""
            have = sum(x["have"] or 0 for x in sigs) or ""
            ratios = [x.get("ratio10") for x in sigs
                      if x.get("ratio10") is not None]
            if not ratios:
                ratios = [x["ratio"] for x in sigs if x["ratio"] is not None]
            # 取覆盖最全的频点（不能平均：L5/C5Q 等部分卫星才发射的频点会拉低均值）
            ratio = round(max(ratios), 2) if ratios else ""
            prp = d["prp"].get(s, {})
            w.writerow([s, nsat, expt, have, ratio,
                        prp.get("cs_total", g.get("csall", "")),
                        g.get("mp1", ""), g.get("mp2", "")])


# ---------------------------------------------------------------------------
# 出图
# ---------------------------------------------------------------------------
def _mean_ratio_by_sys(d):
    """各系统完整率（取覆盖最全的频点）。

    优先 %Rt>10（截止高度角以上真实完整率）：%Ratio 把高度角以下的期望槽位
    也算进去，好数据也常只有 ~75%，会误导。频点之间不能简单平均——L5/C5Q 等
    只有部分卫星发射的频点会把均值拉低（实测 ACRE GPS C1C 99.8%，L5Q 58%），
    所以取系统内最高的 %Rt>10 代表该系统主力频点的完整率。
    """
    out = {}
    for s in ("GPS", "BDS", "GAL", "GLO"):
        rs = [x.get("ratio10") for x in d["signals"] if x["sys"] == s
              and x.get("ratio10") is not None]
        if not rs:
            rs = [x["ratio"] for x in d["signals"] if x["sys"] == s
                  and x["ratio"] is not None]
        if rs:
            out[s] = max(rs)
    return out


def make_plots(d, out_dir, fmt="jpg", which=None, stem="anubis_qc", log=print):
    """画图，返回生成的图片路径列表。which 为 None 表示全画。"""
    os.makedirs(out_dir, exist_ok=True)
    made = []
    want = (set(which) if which else
            {"summary", "ratio", "multipath", "elevation", "skyplot",
             "visibility", "snr"})

    def save(fig, name):
        p = os.path.join(out_dir, "{}_{}.{}".format(stem, name, fmt))
        fig.savefig(p, dpi=200, bbox_inches="tight")
        plt.close(fig)
        made.append(p)
        log("  已生成 " + os.path.basename(p))

    # ---- 1. 质量总览：各系统完整率 + 周跳 ----
    if "summary" in want:
        ratios = _mean_ratio_by_sys(d)
        prps = [(s, d["prp"].get(s, {}).get("cs_total")) for s in ratios]
        if ratios:
            fig, ax = plt.subplots(1, 2, figsize=(11, 4.2))
            ss = list(ratios)
            ax[0].bar(ss, [ratios[s] for s in ss],
                      color=[SYS_COLOR.get(s, "#888") for s in ss])
            ax[0].set_ylim(0, 105)
            ax[0].set_ylabel("完整率 %")
            ax[0].set_title("各系统平均数据完整率")
            for i, s in enumerate(ss):
                ax[0].text(i, ratios[s] + 1.5, "{:.1f}".format(ratios[s]),
                           ha="center", fontsize=9)
            cs = [v or 0 for _, v in prps]
            ax[1].bar(ss, cs, color=[SYS_COLOR.get(s, "#888") for s in ss])
            ax[1].set_ylabel("周跳次数")
            ax[1].set_title("各系统周跳统计（CS_Total）")
            for i, v in enumerate(cs):
                ax[1].text(i, v + max(cs) * 0.02, str(int(v)), ha="center",
                           fontsize=9)
            for a in ax:
                a.spines[["top", "right"]].set_visible(False)
            fig.suptitle("Anubis 数据质量总览", fontweight="bold")
            fig.tight_layout()
            save(fig, "summary")

    # ---- 2. 各信号完整率 ----
    if "ratio" in want:
        # 只画有完整率数值的信号：SBAS 等系统在 .xtr 里常是 '-'（None），
        # 若当成 0% 画会误导。用 %Rt>10（截止高度角以上真实完整率），
        # %Ratio 含高度角以下期望槽位、数值系统性偏低。
        sigs = [x for x in d["signals"]
                if x.get("ratio10") is not None]
        if not sigs:
            sigs = [x for x in d["signals"] if x["ratio"] is not None]
        if sigs:
            labels = ["{} {}".format(x["sys"], x["sig"] + x["code"]) for x in sigs]
            vals = [x.get("ratio10", x["ratio"]) for x in sigs]
            cols = [SYS_COLOR.get(x["sys"], "#888") for x in sigs]
            fig, ax = plt.subplots(figsize=(max(8, 0.45 * len(sigs)), 4.2))
            ax.bar(range(len(sigs)), vals, color=cols)
            ax.set_xticks(range(len(sigs)))
            ax.set_xticklabels(labels, rotation=60, ha="right", fontsize=8)
            ax.set_ylabel("完整率 %")
            ax.set_ylim(0, 105)
            ax.axhline(90, ls="--", lw=0.8, color="#999")
            ax.set_title("各信号类型数据完整率（>截止高度角，虚线=90%）")
            ax.spines[["top", "right"]].set_visible(False)
            fig.tight_layout()
            save(fig, "ratio")

    # ---- 3. 每颗卫星多路径 ----
    if "multipath" in want and d["multipath"]:
        bysys = {}
        for (s, kind), rec in d["multipath"].items():
            if rec["per_sat"]:
                bysys.setdefault(s, {})[kind] = rec
        if bysys:
            ss = [s for s in ("GPS", "BDS", "GAL", "GLO") if s in bysys]
            fig, axes = plt.subplots(len(ss), 1,
                                     figsize=(11, 3.1 * len(ss)), squeeze=False)
            for ax, s in zip(axes[:, 0], ss):
                kinds = sorted(bysys[s])
                prns = sorted({p for k in kinds
                               for p in bysys[s][k]["per_sat"]})
                x = range(len(prns))
                w = 0.8 / max(1, len(kinds))
                for j, k in enumerate(kinds):
                    ys = [bysys[s][k]["per_sat"].get(p) for p in prns]
                    ax.bar([i + j * w for i in x],
                           [y if y is not None else 0 for y in ys],
                           width=w, label="MP{}".format(k[1:]))
                ax.set_xticks([i + w * (len(kinds) - 1) / 2 for i in x])
                ax.set_xticklabels([prn_name(s, p) for p in prns],
                                   fontsize=7, rotation=90)
                ax.set_ylabel("多路径 (cm)")
                ax.set_title("{} 各卫星码多路径".format(s))
                ax.legend(fontsize=8)
                ax.spines[["top", "right"]].set_visible(False)
            fig.tight_layout()
            save(fig, "multipath")

    # ---- 4. 高度角分布 ----
    if "elevation" in want and d["signals"]:
        bins_lbl = [">0", ">5", ">10", ">15", ">20", ">30", ">50", ">70"]
        picked = {}
        for x in d["signals"]:            # 每系统取第一个出现的信号
            # 跳过高度角分箱全为 None 的信号（如 SBAS 在 .xtr 里为 '-'）
            if x["sys"] not in picked and any(b is not None for b in x["ele_bins"]):
                picked[x["sys"]] = x
        if picked:
            fig, ax = plt.subplots(figsize=(8.6, 4.4))
            xs = range(len(bins_lbl))
            for s, x in picked.items():
                bins = x["ele_bins"]
                tot = next((b for b in bins if b), 1) or 1  # 取首个非零总数；全空则兜底 1
                pct = [(b / tot * 100) if b is not None else 0 for b in bins]
                ax.plot(list(xs), pct, "o-", color=SYS_COLOR.get(s, "#888"),
                        label="{} {}({})".format(s, x["sig"] + x["code"],
                                                 prn_name(s, 1)[:1]))
            ax.set_xticks(list(xs))
            ax.set_xticklabels(bins_lbl)
            ax.set_xlabel("高度角 (°)")
            ax.set_ylabel("该高度角以上观测占比 %")
            ax.set_title("观测高度角分布（按系统取代表信号）")
            ax.legend(fontsize=8)
            ax.spines[["top", "right"]].set_visible(False)
            fig.tight_layout()
            save(fig, "elevation")

    # ---- 5. 天空图 ----
    if "skyplot" in want and d["eleazi"]:
        fig = plt.figure(figsize=(7, 7))
        ax = fig.add_subplot(111, projection="polar")
        ax.set_theta_zero_location("N")
        ax.set_theta_direction(-1)
        seen = set()
        for s, slot in d["eleazi"].items():
            els, azs = slot["el"], slot["az"]
            c = SYS_COLOR.get(s, "#888")
            for prn, epts in els.items():
                apts = azs.get(prn, [])
                amap = {t: v for t, v in apts}
                pairs = [(amap[t], v) for t, v in epts if t in amap]
                if not pairs:
                    continue
                az = [math.radians(a) for a, _ in pairs]
                el = [v for _, v in pairs]
                ax.scatter(az, [90 - e for e in el], s=4, alpha=0.5,
                           color=c, label=s if s not in seen else None)
                seen.add(s)
        if seen:
            ax.set_rlim(0, 90)
            ax.set_yticks([0, 30, 60, 90])
            ax.set_yticklabels(["90°", "60°", "30°", "0°"], fontsize=8)
            ax.set_title("卫星天空图（颜色=系统）", pad=18)
            ax.legend(loc="lower left", bbox_to_anchor=(-0.12, -0.08),
                      fontsize=8)
            fig.tight_layout()
            save(fig, "skyplot")
        else:
            plt.close(fig)

    # ---- 6. 卫星起落弧段 ----
    if "visibility" in want and d["sky"]:
        arcs = [(p, a) for p, lst in d["sky"].items() for a in lst]
        if arcs:
            arcs.sort(key=lambda x: x[0])
            fig, ax = plt.subplots(figsize=(10, max(4, 0.28 * len(arcs))))
            def _t(s):
                try:
                    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    return None
            for i, (prn, (beg, end, hours, expt)) in enumerate(arcs):
                b, e = _t(beg), _t(end)
                if b and e:
                    s0 = SYS_LETTER.get("", "")
                    sysn = {v: k for k, v in SYS_LETTER.items()}.get(prn[0])
                    ax.barh(i, (e - b).total_seconds() / 3600, left=b.hour
                            + b.minute / 60 + b.second / 3600,
                            height=0.7,
                            color=SYS_COLOR.get(sysn, "#888"))
            ax.set_xlabel("一天内小时 (h)")
            ax.set_ylabel("卫星")
            ax.set_yticks(range(len(arcs)))
            ax.set_yticklabels([p for p, _ in arcs], fontsize=7)
            ax.set_title("各卫星观测弧段（起落时间）")
            ax.spines[["top", "right"]].set_visible(False)
            fig.tight_layout()
            save(fig, "visibility")

    # ---- 7. 信噪比 ----
    if "snr" in want and d["snr"]:
        fig, ax = plt.subplots(figsize=(max(8, 0.4 * len(d["snr"])), 4.2))
        ks = sorted(d["snr"])
        means = [d["snr"][k]["mean"] or 0 for k in ks]
        ax.bar(range(len(ks)), means,
               color=[SYS_COLOR.get(k[0], "#888") for k in ks])
        ax.set_xticks(range(len(ks)))
        ax.set_xticklabels(["{} {}".format(k[0], k[1])
                            for k in ks], rotation=60, ha="right", fontsize=8)
        ax.set_ylabel("平均信噪比 (dB-Hz)")
        ax.set_title("各信号平均信噪比")
        ax.spines[["top", "right"]].set_visible(False)
        fig.tight_layout()
        save(fig, "snr")

    return made


# ---------------------------------------------------------------------------
# 一条龙
# ---------------------------------------------------------------------------
def find_anubis_exe(candidates):
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return None


def _needs_glo_bias_header(obs):
    """RINEX3 + 带 R(GLONASS) 码观测 + 头里没有 GLONASS COD/PHS/BIS 记录。
    cnvtToRINEX（BKG/Trimble）生成的文件常缺这条，Anubis 2.3.0 在
    t_rinexo3::_check_head 里抛 "Error: GLO BIASES not available!" 并
    退出码 1（报告其实跑出来了），所以要么补记录、要么别让它读 R 系统。"""
    try:
        raw = open(obs, "rb").read(200000)
    except Exception:
        return False
    head = raw[:60].decode("ascii", "replace")
    m = re.match(r"\s*(\d+)\.(\d+)", head)
    if not m or int(m.group(1)) < 3:
        return False
    idx = raw.find(b"END OF HEADER")
    if idx < 0:
        idx = 200000
    txt = raw[:idx].decode("ascii", "replace")
    if "GLONASS COD/PHS/BIS" in txt:
        return False
    # R 系统声明的码观测类型（形如 "R   12 C1C C1P ...  SYS / # / OBS TYPES"，
    # 续行没有 label，整段读到下一段为止）
    lines = txt.splitlines()
    for i, l in enumerate(lines):
        if len(l) > 60 and "SYS / # / OBS TYPES" in l and l[0] == "R":
            j, toks = i + 1, l[:60].split()[1:]
            while j < len(lines) and (len(lines[j]) <= 60
                                      or "SYS / # / OBS TYPES" not in lines[j]):
                toks.extend(lines[j].split())
                j += 1
            if any(t.upper().startswith("C") for t in toks):
                return True
            return False
    return False


def _fix_glo_bias_header(path, log=lambda s: None):
    """给 RINEX3 观测文件补 GLONASS COD/PHS/BIS 头记录（全 0 偏差）。
    只允许对**工作副本**调用——直接改写 path，绝不动用户原文件。
    返回是否补过。"""
    if not _needs_glo_bias_header(path):
        return False
    try:
        raw = open(path, "rb").read()
        idx = raw.find(b"END OF HEADER")
        if idx < 0:
            return False
        # RINEX 规范里 "END OF HEADER" 右对齐在第 61 列（前面有 60 个空格），
        # find 到的是行中间，必须回退到行首再插入，否则会把行搅乱。
        line_start = raw.rfind(b"\n", 0, idx) + 1
        eol = "\r\n" if b"\r\n" in raw[:line_start + 1] else "\n"
        head_txt = raw[:line_start].decode("ascii", "replace")
        lines = head_txt.splitlines()

        def r_codes_of(ls):
            out = []
            for i, l in enumerate(ls):
                if len(l) > 60 and "SYS / # / OBS TYPES" in l and l[0] == "R":
                    j, toks = i + 1, l[:60].split()[1:]
                    while j < len(ls) and (len(ls[j]) <= 60
                                           or "SYS / # / OBS TYPES" not in ls[j]):
                        toks.extend(ls[j].split())
                        j += 1
                    out.extend(t for t in toks
                               if len(t) == 3 and t[0] == "C")
                    break
            return out

        codes = r_codes_of(lines)
        if not codes:
            return False
        block = []
        for k in range(0, len(codes), 4):
            body = "".join(" %-3s%9.3f" % (c, 0.0) for c in codes[k:k + 4])
            block.append(body.ljust(60)[:60] + "GLONASS COD/PHS/BIS")
        ins = "".join(l.ljust(80)[:80] + eol for l in block)
        with open(path, "wb") as f:
            f.write(raw[:line_start] + ins.encode("ascii") + raw[line_start:])
        log("  ⚠ 观测头缺 GLONASS COD/PHS/BIS（Anubis 会报 GLO BIASES 错误），"
            "已自动补 {} 条默认记录（副本，未改原文件）".format(len(block)))
        return True
    except Exception as e:
        log("  ⚠ 补 GLONASS COD/PHS/BIS 失败（{}），仍按原样运行".format(e))
        return False


def _obs_rinex_version(path):
    """读观测文件第一行，返回 (RINEX 版本号, 生成工具名)。读不到返回 (None, "")。"""
    try:
        with open(path, "r", encoding="latin-1", errors="replace") as f:
            l1 = f.readline()
            l2 = f.readline()
        try:
            v = float(l1[:9])
        except ValueError:
            return None, ""
        return v, l2[:20].strip()
    except Exception:
        return None, ""


def run_all(obs, nav=None, exe=None, site=None, beg=None, end=None,
            interval=30, syss=None, ele_cut=10, out=None, fmt="jpg",
            plots=None, cfg_path=None, log=print):
    """
    完整流程：读头 → 生成配置 → 跑 Anubis → 解析 → CSV + 图。
    返回 0 成功 / 非 0 失败。GUI 与命令行共用本函数。
    """
    obs = os.path.abspath(obs)
    if not os.path.isfile(obs):
        log("✗ 找不到观测文件：" + str(obs))
        return 1
    if exe:
        exe = os.path.abspath(exe)
    if not exe or not os.path.isfile(exe):
        log("✗ 找不到 Anubis.exe：" + str(exe))
        return 1
    if nav:
        nav = os.path.abspath(nav)
        if not os.path.isfile(nav):
            log("✗ 找不到导航文件：" + str(nav))
            return 1
    if re.search(r"\.\d{2}d$", obs.lower()):
        log("✗ 观测文件还是 Hatanaka 压缩格式（{}），请先解压成 .NNo 再跑。".format(
            os.path.basename(obs)))
        return 1
    # Anubis 2.3.0（2021-03 编译）早于 RINEX 4.00 规范发布，读不了 4.x 文件：
    # 表现为头读不出来（RINEX header 1980-01-01）+ "marker name not found in
    # configuration" + 退出码 2130。提前识别并给人话提示，别让用户对着
    # 2130 发呆。Septentrio(sbf2rin)/Javad 等新转换器默认输出 RINEX 4。
    rnx_ver, rnx_pgm = _obs_rinex_version(obs)
    if rnx_ver is not None and rnx_ver >= 4:
        log("✗ {} 是 RINEX {:.2f} 文件（{} 生成），Anubis 2.3.0 不支持 RINEX 4，"
            "读不了它的头。".format(os.path.basename(obs), rnx_ver,
                                  rnx_pgm or "未知工具"))
        log("  解决办法（任选其一）：")
        log("  ① 换其他测站或日期——BKG 归档里多数文件是 RINEX 2/3，可直接跑；")
        log("  ② 用 gfzrnx、sbf2rin、Converto 等先把文件转成 RINEX 3；")
        log("  ③ 换用支持 RINEX 4 的质检工具。")
        return 1

    # RINEX3 缺 GLONASS COD/PHS/BIS → Anubis 直接退出码 1，提前在工作副本里补上
    need_glo_fix = _needs_glo_bias_header(obs)

    log("① 读取 RINEX 头（测站/时间/采样间隔）…")
    hdr = read_obs_header(obs)
    # Anubis 用观测文件名的头 4 字符去匹配 <rec>（改名会报 marker name not found），
    # 所以优先用文件名前缀作为站名，其次才用 RINEX 头 MARKER NAME，避免二者不一致时失败。
    base4 = os.path.splitext(os.path.basename(obs))[0][:4]
    site = (site or base4 or hdr["site"] or "").upper()
    t0, t1 = hdr["t0"], hdr["t1"]
    if beg:
        t0 = dt.datetime.strptime(beg, "%Y-%m-%d %H:%M:%S")
    if end:
        t1 = dt.datetime.strptime(end, "%Y-%m-%d %H:%M:%S")
    if t0 is None:
        log("✗ 观测文件头里没有 TIME OF FIRST OBS，请用 --beg 手工指定起始时间。")
        return 1
    if t1 is None:
        t1 = t0.replace(hour=23, minute=59, second=30)
        log("  头里没有 TIME OF LAST OBS，结束时间按当天 23:59:30 处理。")
    if not (t1 > t0):
        log("✗ 结束时间不晚于起始时间：" + str(t0) + " → " + str(t1))
        return 1
    interval = interval or hdr["interval"] or 30
    log("  测站 {} ｜ {} → {} ｜ 采样 {}s".format(site, t0, t1, interval))

    out = os.path.abspath(out or os.path.join(
        os.path.dirname(obs), "anubis_qc_out"))
    os.makedirs(out, exist_ok=True)
    xtr = os.path.join(out, "{}_qc.xtr".format(site.lower()))
    logf = os.path.join(out, "anubis.log")

    # Anubis 2.x 的 C++ iostream 打不开含中文/非 ASCII 的路径（实测退出码 6，
    # "Exception opening file ... iostream stream error"）→ 工具箱装在中文目录时
    # 先把数据/配置暂存到纯 ASCII 临时目录里跑，跑完把结果搬回输出目录。
    def _is_ascii(s):
        try:
            s.encode("ascii")
            return True
        except UnicodeEncodeError:
            return False

    work = None
    # cfg / xtr / log 必须落 ASCII 路径（Anubis 的 C++ iostream 不认中文），
    # 所以 scratch 目录始终要建；但 exe 用共享缓存（不逐站拷），obs/nav
    # 只有本身不是 ASCII（或需要补 GLONASS 头）时才拷进来。
    exe_shared = _shared_exe_copy(exe) or exe
    need_obs_copy = bool(obs) and (not _is_ascii(obs) or need_glo_fix)
    need_nav_copy = bool(nav) and not _is_ascii(nav)

    def _cleanup_work():
        """把 xtr/log 搬回输出目录并删除临时目录。
        失败/崩溃路径也必须调（以前只在成功路径清理，
        Anubis 一失败就留一个含 obs 拷贝的目录在 %TEMP% 里）。
        必须无条件定义：纯 ASCII 路径没有 work 也会走到这里的调用。"""
        nonlocal work
        if not work:
            return
        try:
            if os.path.isfile(xtr_run):
                shutil.copy2(xtr_run, xtr)
            if os.path.isfile(logf_run):
                shutil.copy2(logf_run, logf)
        except Exception:
            pass
        try:
            shutil.rmtree(os.path.dirname(work), ignore_errors=True)
        except Exception:
            pass
        work = None

    if not all(_is_ascii(x) for x in (exe_shared, obs, out)) or need_obs_copy \
            or need_nav_copy or need_glo_fix:
        base = next((c for c in (tempfile.gettempdir(),
                                 os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Temp"),
                                 r"C:\ProgramData")
                     if _is_ascii(c) and os.path.isdir(c)), None)
        if base is None:
            log("✗ 路径含中文，且找不到可用的 ASCII 临时目录，无法运行 Anubis。")
            return 1
        work = os.path.join(tempfile.mkdtemp(prefix="anubis_work_"), "run")
        os.makedirs(work, exist_ok=True)
        log("  使用临时目录中转（Anubis 不支持中文路径）：" + work)
        exe_run = exe_shared      # 共享缓存里的副本，永远 ASCII

        # 必须保留原始文件名：Anubis 用观测文件名的头 4 字符当测站名去匹配 <rec>，
        # 改名（如 obs.25o → 头 4 字符变成 "OBS."）会报
        # "marker name not found in configuration" 然后退出。
        if need_obs_copy:
            obs_run = os.path.join(work, os.path.basename(obs))
            shutil.copy2(obs, obs_run)
            if need_glo_fix:
                _fix_glo_bias_header(obs_run, log)
        else:
            obs_run = obs
        nav_run = None
        if nav:
            if need_nav_copy:
                nav_run = os.path.join(work, os.path.basename(nav))
                shutil.copy2(nav, nav_run)
            else:
                nav_run = nav
        cfg_run = os.path.join(work, "anubis_cfg.xml")
        xtr_run = os.path.join(work, os.path.basename(xtr))
        logf_run = os.path.join(work, "anubis.log")
    else:
        exe_run, obs_run, nav_run = exe, obs, nav
        cfg_run = os.path.abspath(cfg_path or os.path.join(out, "anubis_cfg.xml"))
        xtr_run, logf_run = xtr, logf

    log("② 生成配置 anubis_cfg.xml")
    # 防御性提示：Anubis 拿观测文件名的头 4 字符当测站名去匹配配置里的 <rec>，
    # 对不上会直接闪退（实测退出码 553，1~2 秒内死掉、没有任何 .xtr）。
    # 正常途径下不会发生；万一发生（如曾经出现的并发解压串文件 bug），
    # 至少给人一句能看懂的提示，而不是一串退出码。
    _obs_bn = os.path.basename(obs_run)
    if site and _obs_bn[:4].upper() != site.upper()[:4]:
        log("⚠ 观测文件名「{}」的头 4 字符与测站「{}」对不上——Anubis 靠文件名"
            "认测站，不匹配会直接退出（退出码 553）。请确认观测文件与该测站"
            "对应。".format(_obs_bn, site))
    build_config(cfg_run, beg=t0.strftime("%Y-%m-%d %H:%M:%S"),
                 end=t1.strftime("%Y-%m-%d %H:%M:%S"), site=site,
                 interval=interval, syss=syss or "GPS GLO GAL BDS SBS -QZS -IRN",
                 ele_cut=ele_cut, rinexo=obs_run, rinexn=nav_run,
                 xtr=xtr_run, logf=logf_run)
    if work:      # 给输出目录留一份配置与日志位置说明
        shutil.copy2(cfg_run, os.path.join(out, "anubis_cfg.xml"))

    log("③ 运行 Anubis 质量检测 …")

    def _cfg(nav_path):
        build_config(cfg_run, beg=t0.strftime("%Y-%m-%d %H:%M:%S"),
                     end=t1.strftime("%Y-%m-%d %H:%M:%S"), site=site,
                     interval=interval,
                     syss=syss or "GPS GLO GAL BDS SBS -QZS -IRN",
                     ele_cut=ele_cut, rinexo=obs_run, rinexn=nav_path,
                     xtr=xtr_run, logf=logf_run)

    def _run_anu():
        rr = subprocess.run([exe_run, "-x", cfg_run],
                            cwd=os.path.dirname(cfg_run),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace",
                            timeout=3600,
                            creationflags=_NO_WINDOW)   # 不弹黑色控制台窗口
        # Anubis 常打印一行无害的 "Incomplete command-line argument"
        # （它期望再带一个可选的位置参数 root 设置文件；不给就用内置默认 root +
        #  -x 指定的配置，实测配置被完整应用）。故不以该行判成败，只认退出码。
        for line in (rr.stdout or "").splitlines():
            ls = line.strip()
            if ls:
                log("  [anubis] " + ls[:160])
        return rr.returncode

    rc_anu = None
    try:
        rc_anu = _run_anu()
        # ★ 崩溃兜底：某些测站自带的 RINEX3 混合星历（…_MN.rnx）会让 Anubis 2.3.0
        #   读到一半直接崩（退出码 0xC0000409 / 3221226505，栈缓冲区溢出）。
        #   2026-10-20 压测交叉验证：好 obs + 坏 nav 崩、坏 obs + 好 nav 正常
        #   → 问题在星历文件。这里退到【不带星历】模式再跑一次，至少能拿到
        #   多路径等不依赖星历的统计（完整率/高度角会缺，但总比崩掉什么都没有强）。
        if rc_anu is not None and rc_anu >= 0x80000000 and nav_run:
            log("⚠ Anubis 读星历文件时崩溃（退出码 {}）。改用【不带星历】模式"
                "重试一次：完整率/高度角/天空图会缺，多路径等仍可算。"
                .format(rc_anu))
            _cfg(None)
            rc_anu = _run_anu()
    except FileNotFoundError:
        log("✗ 无法启动 Anubis.exe（文件被占用或路径不对）。")
        _cleanup_work()
        return 1
    except subprocess.TimeoutExpired:
        log("✗ Anubis 运行超时（>1 小时）。")
        _cleanup_work()
        return 1

    # 退出码非 0 但报告已经生成且有内容 → 给警告后继续解析，别把报告丢掉
    if rc_anu != 0:
        probe = xtr_run if os.path.isfile(xtr_run) else None
        usable = False
        if probe:
            try:
                dd = parse_xtr_file(probe)
                usable = bool(dd.get("totsum") or dd.get("signals")
                              or dd.get("multipath"))
            except Exception:
                usable = False
        if not usable:
            log("✗ Anubis 退出码 {}，请看日志：{}".format(rc_anu, logf))
            _cleanup_work()
            return 1
        log("⚠ Anubis 退出码 {}，但报告已生成且有内容"
            "（常见为 SYS / PHASE SHIFT 之类的告警，或已退到无星历模式），"
            "带警告继续解析。".format(rc_anu))

    _cleanup_work()

    if not os.path.isfile(xtr):
        # 兜底：有些版本按 $(rec) 命名输出
        cands = [p for p in os.listdir(out) if p.lower().endswith(".xtr")]
        if not cands:
            log("✗ 没找到 .xtr 输出，检查 anubis.log：{}".format(logf))
            # 退出码 0 却没报告，通常是观测文件里有坏行，Anubis 整份跳过了
            hint = ""
            try:
                lt = open(logf, "r", encoding="utf-8",
                          errors="replace").read()
            except OSError:
                lt = ""
            if "data line probably incomplete" in lt or "decoding problem" in lt:
                hint = ("（日志里有『data line probably incomplete / decoding problem』："
                        "观测文件里存在不完整/损坏的观测行，Anubis 会整份跳过。"
                        "这是数据本身的问题，换一天或换一个镜像重下这份观测文件再试。）")
            elif "marker name not found" in lt:
                hint = "（日志里有『marker name not found』：测站名与配置对不上。）"
            if hint:
                log("  " + hint)
            return 1
        xtr = os.path.join(out, cands[0])
    log("  输出报告 " + os.path.basename(xtr))

    log("④ 解析 xtr …")
    d = parse_xtr_file(xtr)
    if not d["totsum"] and not d["signals"]:
        log("✗ xtr 里没解析到统计行，报告可能为空。")
        return 1

    csv_path = os.path.join(out, "{}_qc_summary.csv".format(site.lower()))
    write_summary_csv(d, csv_path)
    log("  汇总表 " + os.path.basename(csv_path))

    log("⑤ 出图（格式 {}）…".format(fmt))
    fmt = (fmt or "jpg").lower()
    if fmt == "jpeg":
        fmt = "jpg"
    made = make_plots(d, out, fmt=fmt, which=plots, log=log)

    if not made and not d["signals"]:
        log("⚠ 图片为 0 张：解析到 0 个有效信号，通常是因为缺少广播星历（导航文件），"
            "Anubis 无法计算卫星几何，故不出高度角/天空图等质量图。请补上导航文件后再跑。")
    elif not made:
        log("⚠ 图片为 0 张：本次未生成任何质量图（可能数据本身无有效信号）。")

    # ⑥ 自动生成质量总结 HTML（同目录 qc_summary.py；缺失不影响主流程）
    log("⑥ 生成质量总结 …")
    try:
        try:
            import qc_summary
        except ImportError:
            # 被 importlib 从磁盘加载时 sys.path 里没有本模块目录，补一下
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import qc_summary
        qc_summary.generate_summary(xtr, log=log)
    except Exception as e:
        log("（质量总结生成失败，不影响主结果：{}）".format(e))

    log("✔ 完成：共 {} 张图 + 1 个 CSV + 1 个质量总结，目录 {}".format(len(made), out))
    return 0


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------
def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        description="Anubis 数据质量检测一条龙：配置生成 → 运行 → 解析 → 出图")
    ap.add_argument("--obs", help="观测文件 RINEX o / rnx")
    ap.add_argument("--nav", help="广播星历（可留空，但高度角/天空图需要它）")
    ap.add_argument("--exe", help="Anubis.exe 路径")
    ap.add_argument("--site", help="测站 4 字码（默认从 RINEX 头 MARKER NAME 读）")
    ap.add_argument("--beg", help='起始时间 "YYYY-MM-DD HH:MM:SS"（默认读头）')
    ap.add_argument("--end", help="结束时间（默认读头）")
    ap.add_argument("--int", dest="interval", type=float, help="采样间隔秒")
    ap.add_argument("--ele-cut", type=float, default=10, help="截止高度角（默认 10）")
    ap.add_argument("--out", help="输出目录（默认 obs 目录/anubis_qc_out）")
    ap.add_argument("--fmt", default="jpg",
                    help="图片格式 png/jpg/svg/pdf（默认 jpg）")
    ap.add_argument("--plots", default=None,
                    help="要画的图，逗号分隔：summary,ratio,multipath,"
                         "elevation,skyplot,visibility,snr；默认全画")
    ap.add_argument("--xtr", help="已有 xtr 直接解析出图（跳过 ①②③）")
    a = ap.parse_args(argv)

    log = lambda m: print(m, flush=True)

    if a.xtr:
        if not os.path.isfile(a.xtr):
            log("✗ 找不到 xtr：" + a.xtr)
            return 1
        out = os.path.abspath(a.out or os.path.join(
            os.path.dirname(a.xtr), "anubis_qc_out"))
        os.makedirs(out, exist_ok=True)
        d = parse_xtr_file(a.xtr)
        csv_path = os.path.join(out, "anubis_qc_summary.csv")
        write_summary_csv(d, csv_path)
        made = make_plots(d, out, fmt=a.fmt, which=a.plots, log=log)
        # 顺手生成质量总结（对已有报告复盘时最常用）；
        # 图片在 out 目录，需显式指定 img_dir
        try:
            try:
                import qc_summary
            except ImportError:
                sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
                import qc_summary
            qc_summary.generate_summary(a.xtr, out_path=a.out,
                                        img_dir=out, log=log)
        except Exception as e:
            log("（质量总结生成失败：{}）".format(e))
        log("✔ 完成：{} 张图 + CSV，目录 {}".format(len(made), out))
        return 0

    return run_all(obs=a.obs, nav=a.nav, exe=a.exe, site=a.site, beg=a.beg,
                   end=a.end, interval=a.interval, ele_cut=a.ele_cut,
                   out=a.out, fmt=a.fmt,
                   plots=(set(a.plots.split(",")) if a.plots else None),
                   log=log)


if __name__ == "__main__":
    sys.exit(main())
