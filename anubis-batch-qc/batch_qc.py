# -*- coding: utf-8 -*-
r"""
大批量 Anubis 数据质量检测 + 对比分析（最复杂真实场景版）
================================================================

把一整个文件夹（可以递归、可以混着 RINEX2/RINEX3、可以压缩/未压缩/混合星历）丢给
本脚本，它会：

  1. **全面盘点输入**：递归扫描所有文件，识别观测/星历，把打混进来的非 RINEX
     文件、空文件、重名重复文件单独检索出来，写进《输入文件清单.csv》；
  2. 识别站码/年/年积日（文件名解析失败再读 RINEX 头双保险），自动按日期匹配
     广播星历（本地没有可联网补 BRDC）；
  3. 多线程并行跑 anubis_qc.run_all（**同进程线程池**——打包成 exe 后机器上没有
     python，不能再 spawn 子进程，这是冻结环境唯一可行的并行方式）；
  4. 输出成**一个结果大包**，里面每个测站一个自己的小文件夹：

        <结果大包>/                                ← 总结果分析放在这一层
          ├── ACRE_2025202/                       ← 每站一个小文件夹（各自的数据）
          │     ├── ACRE_数据质量总结.html         ← 该站的小结果分析（完整率/多路径/
          │     ├── acre_qc_summary.csv + 7 张质量图 + .xtr 原始报告   天空图/结论）
          │     └── result.json / batch_one.log    ← 机器可读结果 + 运行日志
          ├── BJFS_2025080/ …
          ├── batch_report.html                   ← 总结果分析（本报告）
          ├── batch_summary.csv                   ← 总表（含"数据不全标注"列）
          └── 输入文件清单.csv                     ← 输入盘点（打混/缺星历/未识别全在这）

  5. **数据不全自动标注**：缺广播星历、无有效观测、完整率过低、时段不足、质量
     异常、运行失败都会写进每站 result.json 和总报告专门章节。

单文件用法（被主程序并行调用，一般不用手敲）：
    python batch_qc.py --one <obs> <nav> <out_dir>

批量用法：
    python batch_qc.py <数据文件夹> \
        [--out 结果目录] [--workers 6] [--exe Anubis.exe] \
        [--fmt jpg] [--ele-cut 10] [--no-resume] [--prune-images] \
        [--download-nav] [--no-recursive] [--dry-run]

说明：
  * 默认只处理本地文件；加 --download-nav 后若文件夹里找不到匹配星历，会联网到 BKG
    补一份标准 BRDC 混合星历（需要网络）。
  * 默认断点续跑：结果目录里已有 result.json 且 rc=0 的站会跳过。
  * --prune-images 会在每站跑完后删掉独立的 .jpg/.png（每站的总结 HTML 已把图
    base64 内嵌，删了也不影响查看），大批量时省磁盘。
"""
import argparse
import base64
import csv
import datetime as dt
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

# ---------------------------------------------------------------------------
# 路径自适配：定位本工具的真实源码目录（含 anubis_qc.py / qc_summary.py /
# data_fetch.py）和 Anubis.exe。优先用脚本所在目录，找不到再退到已知安装位置。
# ---------------------------------------------------------------------------
HERE = os.path.dirname(os.path.abspath(__file__))
_CODE_CANDIDATES = [
    HERE,
    os.environ.get("GNSS_ANALYSIS_CODE", os.path.join(HERE, "..", "..", "源码", "Python分析代码")),
]
EXE_CANDIDATES = [
    os.environ.get("ANUBIS_EXE", os.path.join(HERE, "..", "..", "bin", "Anubis", "Anubis.exe")),
]


def _first_existing(paths):
    for p in paths:
        if p and os.path.isfile(p):
            return os.path.abspath(p)
    return None


CODE = None
for _c in _CODE_CANDIDATES:
    if _c and os.path.isfile(os.path.join(_c, "anubis_qc.py")):
        CODE = os.path.abspath(_c)
        break
if CODE is None:
    CODE = HERE

ANUBIS_EXE = None  # 由参数或自动探测填充


def _load_mod(name, fname):
    """加载核心模块；同一路径只 exec 一次（线程池内复用 sys.modules 缓存）。"""
    path = os.path.join(CODE, fname)
    cur = sys.modules.get(name)
    if cur is not None and getattr(cur, "__file__", None) == path:
        return cur
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


# ---------------------------------------------------------------------------
# 文件名 → 元数据（站码 / 年 / 年积日）
# ---------------------------------------------------------------------------
_RX_RNX3 = re.compile(r"^[A-Za-z0-9]{4}\d{2}[A-Za-z0-9]{3}_(R|S)_", re.I)
# RINEX2 观测：ssssdddX.YYo / ssssdddX.YYd（hatanaka）；ssss=站码, ddd=年积日,
# X=文件周期, YY=2 位年。用分组精确取，避免全局搜索把 "tst22010" 里的 "220" 当成年积日。
_RX_RNX2_OBS = re.compile(
    r"^([A-Za-z0-9]{4})(\d{3})([A-Za-z0-9])[.](\d{2})[oOdD]", re.I)
_RX_RNX2_NAV = re.compile(
    r"^([A-Za-z0-9]{4})(\d{3})([A-Za-z0-9])[.](\d{2})[nNgGlLpP]", re.I)
_RX_BRDC = re.compile(r"^BRDC", re.I)
_RX_RNX3_DATE = re.compile(r"_(R|S)_(\d{4})(\d{3})\d{4}")


def _logical_name(basename):
    """去掉压缩 / Hatanaka 后缀，得到"逻辑文件名"，用于类型判定。"""
    n = basename
    n = re.sub(r"\.(gz|Z|zip)$", "", n, flags=re.I)
    n = re.sub(r"\.crx$", "", n, flags=re.I)
    return n


def is_obs_file(path):
    n = _logical_name(os.path.basename(path))
    return bool(_RX_RNX3.match(n) or _RX_RNX2_OBS.match(n))


def is_nav_file(path):
    n = _logical_name(os.path.basename(path))
    if _RX_BRDC.match(n):
        return True
    if _RX_RNX3.match(n):
        # RINEX3 观测和星历都长这样，靠结尾区分：
        #   _MN.rnx = 混合导航；_MO.rnx / _MO.crx = 观测（_R_ 多系统 / _S_ 单系统都算）
        # 以前只要 .rnx 就当星历，会把 BKG 的 RINEX3 观测误判成星历
        low = n.lower()
        if low.endswith(("_mn.rnx", "_mn.crx", "_mn.crx.gz")) or "mn.rnx" in low \
                or low.endswith("n"):
            return True
    if _RX_RNX2_NAV.match(n):
        return True
    return False


def _yy_to_year(yy):
    yy = int(yy)
    cur = dt.date.today().year % 100
    return 2000 + yy if yy <= cur + 1 else 1900 + yy


def meta_from_filename(path):
    """尽力从文件名抠出 (site, year, doy)；拿不到返回 (None, None, None)。"""
    base = os.path.basename(path)
    n = _logical_name(base)
    m = _RX_RNX3.match(n)
    if m:
        mm = _RX_RNX3_DATE.search(n)
        if mm:
            y, d = int(mm.group(2)), int(mm.group(3))   # 组1=R/S，组2=年，组3=积日
            return base[:4].upper(), y, d
    m = _RX_RNX2_OBS.match(n)
    if m:
        # 分组精确取：站码=组1, 年积日=组2, 2位年=组4
        return m.group(1).upper(), _yy_to_year(m.group(4)), int(m.group(2))
    return None, None, None


def nav_date(path):
    """从星历文件名抠 (year, doy)；拿不到返回 (None, None)。"""
    n = _logical_name(os.path.basename(path))
    m = _RX_RNX3_DATE.search(n)
    if m:
        return int(m.group(2)), int(m.group(3))     # 组1=R/S，组2=年，组3=积日
    m = re.search(r"brdc(\d{3})0[.](\d{2})n", n, re.I)   # 老命名 brdcDDD0.YYn.Z
    if m:
        return _yy_to_year(m.group(2)), int(m.group(1))
    m = _RX_RNX2_NAV.match(n)                            # 站级 RINEX2 星历
    if m:
        return _yy_to_year(m.group(4)), int(m.group(2))
    return None, None


# ---------------------------------------------------------------------------
# 解压（保留原文件名，不改用户原文件）
# ---------------------------------------------------------------------------
def prepare_file(src, work, df):
    """把 src 拷到 work 并保留原文件名解压，返回最终可用路径。"""
    base = os.path.basename(src)
    dst = os.path.join(work, base)
    # 同路径（src 本来就在 work 里）时 copy2 会撞 Windows 文件占用，直接用原件
    if os.path.abspath(src) != os.path.abspath(dst):
        shutil.copy2(src, dst)
    low = dst.lower()
    if low.endswith(".z"):
        dst = df.gunzip_if_needed(dst)
        low = dst.lower()
    if low.endswith(".gz") and ".crx.gz" not in low:
        dst = df.gunzip_if_needed(dst)
        low = dst.lower()
    if "crx" in low or re.search(r"\.\d{2}d$", low):
        dst = df._hatanaka_decompress(dst)
    return dst


# ---------------------------------------------------------------------------
# 单文件处理（被 --one 调用；独立子进程）
# ---------------------------------------------------------------------------
def run_one(obs, nav, out, exe, fmt="jpg", ele_cut=10, prune=False, log_cb=None):
    """单文件质量检测（供批量并行调用；线程安全：每个任务独立 out 目录）。

    exe    : Anubis.exe 路径（必须显式传入——冻结 exe 环境下机器上没有 python，
             无法再 spawn 一个 python 子进程，只能同进程多线程直接调 run_all）。
    log_cb : 可选回调，接收单行日志字符串（不传则只写 batch_one.log）。
    """
    t0 = time.time()
    work = scratch = None
    os.makedirs(out, exist_ok=True)
    logf = open(os.path.join(out, "batch_one.log"), "w",
                encoding="utf-8", errors="replace")
    res = {"station": "?", "year": None, "doy": None, "obs": obs, "nav": nav,
           "out": out, "rc": None, "verdict": "?", "n_imgs": 0, "secs": 0,
           "outcome": "FAIL", "note": "", "metrics": {},
           "flags": [], "incomplete": False}

    def lg(s):
        line = "[{:7.1f}s] {}".format(time.time() - t0, s)
        logf.write(line + "\n")
        logf.flush()
        if log_cb:
            try:
                log_cb(line)
            except Exception:
                pass

    try:
        anubis = _load_mod("anubis_qc", "anubis_qc.py")
        qc = _load_mod("qc_summary", "qc_summary.py")
        df = _load_mod("data_fetch", "data_fetch.py")

        site, year, doy = meta_from_filename(obs)
        res["station"], res["year"], res["doy"] = site, year, doy
        if not site or not year or not doy:
            lg("无法从文件名解析站码/年/年积日，改读 RINEX 头")
            try:
                hdr = anubis.read_obs_header(obs)
                if hdr.get("t0"):
                    site = hdr["site"] or site
                    year, doy = hdr["t0"].year, hdr["t0"].timetuple().tm_yday
                    res["station"], res["year"], res["doy"] = site, year, doy
            except Exception as e:
                lg("读头失败: " + str(e))

        # RINEX4 提前识别（run_all 也会拦，这里先记一笔 SKIP）
        rv, _ = anubis._obs_rinex_version(obs)
        if rv is not None and rv >= 4:
            res["outcome"] = "SKIP_RINEX4"
            res["note"] = "RINEX4 文件，Anubis 2.3.0 不支持"
            res["flags"] = ["RINEX4不支持"]
            res["incomplete"] = True
            res["secs"] = round(time.time() - t0, 1)
            lg("RINEX4 跳过")
            _dump(res, out, logf)
            return 0

        # 解压 obs / nav（保留原文件名）。解压目标优先用 ASCII 临时目录：
        # Anubis 的 C++ iostream 读不了中文路径，产物直接落 %TEMP% 可被
        # run_all 零拷贝使用；以前解压到中文 out\_work 后再拷进 ASCII 中转，
        # 一份 20MB 的观测文件等于写两遍磁盘。
        work = os.path.join(out, "_work")
        os.makedirs(work, exist_ok=True)
        scratch = tempfile.mkdtemp(prefix="anubis_prep_")
        obs2 = prepare_file(obs, scratch, df)
        res["obs_kind"] = "obs3" if _RX_RNX3.match(_logical_name(
            os.path.basename(obs))) else "obs2"
        nav2 = None
        if nav:
            nav2 = prepare_file(nav, scratch, df)
            res["nav_kind"] = "nav"
        else:
            res["flags"].append("缺广播星历")

        _date = (dt.date(year, 1, 1) + dt.timedelta(days=doy - 1))
        beg = "{} 00:00:00".format(_date)
        end = "{} 23:59:30".format(_date)
        lg("run_all: obs={} nav={} site={} {}-{}".format(
            os.path.basename(obs2), os.path.basename(nav2) if nav2 else "无",
            site, year, doy))
        rc = anubis.run_all(obs=obs2, nav=nav2, exe=exe, site=site,
                            beg=beg, end=end, interval=30, ele_cut=ele_cut,
                            out=out, fmt=fmt, log=lg)
        res["rc"] = rc

        # 定位产出
        xtr = None
        summary_html = None
        for root, _, files in os.walk(out):
            for fn in files:
                if fn.lower().endswith(".xtr") and xtr is None:
                    xtr = os.path.join(root, fn)
                if "数据质量总结.html" in fn and summary_html is None:
                    summary_html = os.path.join(root, fn)
        imgs = [f for f in os.listdir(out)
                if f.lower().endswith((".jpg", ".jpeg", ".png", ".svg"))]
        res["n_imgs"] = len(imgs)

        if rc != 0 or not xtr:
            res["outcome"] = "FAIL"
            res["note"] = "run_all 返回 rc={}（见 batch_one.log / anubis.log）".format(rc)
            res["flags"].append("检测失败")
            res["incomplete"] = True
            lg("FAIL rc={}".format(rc))
            _dump(res, out, logf)
            return 0

        # 提取指标 + 结论
        d = anubis.parse_xtr_file(xtr)
        m, epochs = qc._sys_metrics(d)
        tot = d["totsum"][0] if d["totsum"] else {}
        best_ratio = None
        for s, x in m.items():
            if s == "SBS":
                continue
            if x.get("ratio") is not None:
                best_ratio = x["ratio"] if best_ratio is None else max(
                    best_ratio, x["ratio"])
        metrics = {}
        for s, x in m.items():
            metrics[s] = {
                "nsat": x.get("nsat"), "ratio": x.get("ratio"),
                "cs_total": x.get("cs_total"),
                "cs_per_1k": x.get("cs_per_1k"),
                "mp1": x.get("mp1"), "snr": x.get("snr"),
                "ele30": x.get("ele30"), "arcs": x.get("arcs"),
                "arc_hours": x.get("arc_hours"),
                "expt": x.get("expt"), "have": x.get("have")}
        metrics["_total"] = {
            "have": tot.get("have"), "expt": tot.get("expt"),
            "ratio": best_ratio,
            "hours": tot.get("hours"), "sample": tot.get("sample"),
            "epochs": epochs,
            "slips": tot.get("slips")}
        res["metrics"] = metrics

        verdict = "?"
        if summary_html and os.path.isfile(summary_html):
            try:
                txt = open(summary_html, encoding="utf-8",
                           errors="replace").read()
                mm = re.search(r'一句话结论.{0,80}?class="(ok|warn|bad)"',
                               txt, re.S)
                if mm:
                    verdict = mm.group(1)
            except Exception:
                pass
        res["verdict"] = verdict
        res["summary_html"] = summary_html
        res["outcome"] = "OK" if verdict != "?" else "OK_NC"
        res["note"] = ("缺广播星历（仅多路径/信噪比类图）" if res["n_imgs"] < 7
                       and res["nav_kind"] != "nav" else "")
        res["secs"] = round(time.time() - t0, 1)

        # ---- 数据不全自动标注 ----
        tot_m = metrics.get("_total", {})
        have = tot_m.get("have") or 0
        expt = tot_m.get("expt") or 0
        if have <= 0:
            res["flags"].append("无有效观测")
        elif expt and have < 0.6 * expt:
            res["flags"].append("完整率过低({:.1f}%)".format(
                tot_m.get("ratio") or 0.0))
        hrs = tot_m.get("hours")
        if hrs and hrs < 12:
            res["flags"].append("时段不足({:.1f}h)".format(hrs))
        if verdict == "bad":
            res["flags"].append("质量异常")
        res["incomplete"] = bool(res["flags"])

        lg("OK verdict={} imgs={} secs={:.0f} flags={}".format(
            verdict, res["n_imgs"], res["secs"],
            "；".join(res["flags"]) or "无"))

        if prune:
            for f in imgs:
                try:
                    os.remove(os.path.join(out, f))
                except OSError:
                    pass

    except BaseException as e:      # 连 SystemExit 也要兜住
        import traceback
        res["outcome"] = "FAIL"
        res["note"] = "EXC: {}".format(e)
        res["flags"].append("检测失败(异常)")
        res["incomplete"] = True
        logf.write(traceback.format_exc()[-800:])
        res["secs"] = round(time.time() - t0, 1)
    finally:
        # 无论成功失败都清理解压中转（成功路径以前只删 work 不删 scratch，
        # 失败路径两个都不删 → 批量跑几百个站后 %TEMP% 里堆一大堆）
        for d in (work, scratch):
            if d:
                shutil.rmtree(d, ignore_errors=True)
    _dump(res, out, logf)
    return 0


def _dump(res, out, logf):
    res["secs"] = round(res.get("secs", 0), 1)
    with open(os.path.join(out, "result.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    try:
        logf.close()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 扫描 + 星历匹配
# ---------------------------------------------------------------------------
def scan_folder(folder, recursive, exclude_dir=None):
    """扫描观测文件 + 星历候选池。

    去重键是"逻辑文件名"（剥掉 .gz/.Z/.crx 等压缩后缀后的小写名）——
    同一目录和子目录里出现同名文件的多个副本（未压缩+压缩、下载残留），
    只算第一份，否则同一测站会被并行跑两遍、写乱同一个结果目录。
    """
    obs_files = []
    nav_pool = []          # (path, year, doy)
    seen_logical = set()
    exclude_dir = os.path.abspath(exclude_dir) if exclude_dir else None
    walker = os.walk(folder)
    for root, dirs, files in walker:
        # 递归扫描时不要把"结果输出目录"自己也扫进去（会引发重复处理/文件占用）
        if exclude_dir and os.path.abspath(root).startswith(exclude_dir):
            dirs[:] = []
            continue
        if not recursive:
            dirs[:] = []
        for fn in files:
            p = os.path.join(root, fn)
            # 星历判定更具体（BRDC 前缀 / RINEX2 .YYn），必须先于观测判定，
            # 否则 BRDC00IGS_R_… 会被 RINEX3 观测正则误抓成观测文件
            if is_nav_file(p):
                y, d = nav_date(p)
                nav_pool.append((p, y, d))
            elif is_obs_file(p):
                logical = _logical_name(fn).lower()
                if logical in seen_logical:
                    continue
                seen_logical.add(logical)
                obs_files.append(p)
    return obs_files, nav_pool


# 本工具自己产出的文件后缀（盘点时不当成用户"打混"的文件）
_SELF_OUT_EXTS = (".xtr", ".html", ".htm", ".json", ".log", ".csv",
                  ".png", ".jpg", ".jpeg", ".svg", ".pdf")


def _obs_kind(path):
    """"obs3" / "obs2"（按逻辑文件名判定，压缩后缀已剥掉）。"""
    return "obs3" if _RX_RNX3.match(
        _logical_name(os.path.basename(path))) else "obs2"


def _kb(size):
    return round((size or 0) / 1024.0, 1)


def scan_inventory(folder, recursive=True, exclude_dir=None):
    """全面盘点输入文件夹——打混进来的文件也能检索出来。

    返回 dict：
      obs     : [(path, site, year, doy, size)]  站码/日期解析成功的观测
      obs_bad : [(path, reason)]                 像观测但站码/日期解析失败
      nav     : [(path, year, doy, size)]        星历（year/doy 可能为 None）
      unknown : [(path, size)]                   非 RINEX 文件（打混进来的）
      empty   : [path]                           0 字节文件
      dup     : [(path, keep_path)]              逻辑重名（同名文件出现多次）
      selfout : [path]                           本工具历史产出（旧结果目录残留）
      subdirs : [path]                           子目录
    """
    res = {"obs": [], "obs_bad": [], "nav": [], "unknown": [], "empty": [],
           "dup": [], "selfout": [], "subdirs": []}
    exclude_dir = os.path.abspath(exclude_dir) if exclude_dir else None
    seen_logical = {}
    for root, dirs, files in os.walk(folder):
        if exclude_dir and os.path.abspath(root).startswith(exclude_dir):
            dirs[:] = []
            continue
        if not recursive:
            dirs[:] = []
        if root != folder and recursive:
            res["subdirs"].append(root)
        for fn in files:
            p = os.path.join(root, fn)
            try:
                size = os.path.getsize(p)
            except OSError:
                size = 0
            if size == 0:
                res["empty"].append(p)
                continue
            # 星历判定更具体，必须先于观测判定
            if is_nav_file(p):
                y, d = nav_date(p)
                res["nav"].append((p, y, d, size))
                seen_logical[_logical_name(fn).lower()] = p
            elif is_obs_file(p):
                logical = _logical_name(fn).lower()
                if logical in seen_logical:
                    res["dup"].append((p, seen_logical[logical]))
                    continue
                seen_logical[logical] = p
                site, year, doy = meta_from_filename(p)
                if site and year and doy:
                    res["obs"].append((p, site, year, doy, size))
                else:
                    res["obs_bad"].append((p, "站码/年/年积日解析失败"
                                            "（文件名不规范，读头也失败）"))
                seen_logical[_logical_name(fn).lower()] = p
            elif fn.lower().endswith(_SELF_OUT_EXTS):
                res["selfout"].append(p)
            else:
                res["unknown"].append((p, size))
    return res


def _rel(path, base):
    """相对路径 + 正斜杠（报告里做超链接用）。"""
    try:
        return os.path.relpath(path, base).replace("\\", "/")
    except Exception:
        return os.path.basename(path)


def match_nav(nav_pool, year, doy):
    if not nav_pool or not year or not doy:
        return None
    # 优先：同日期的 BRDC 标准星历
    brdc_same = [p for p, y, d in nav_pool
                 if y == year and d == doy and _RX_BRDC.match(
                     os.path.basename(p))]
    if brdc_same:
        return brdc_same[0]
    same = [p for p, y, d in nav_pool if y == year and d == doy]
    if same:
        return same[0]
    return None


# ---------------------------------------------------------------------------
# 批量调度（主流程）
# ---------------------------------------------------------------------------
def main_batch(folder, args):
    folder = os.path.abspath(folder)
    if not os.path.isdir(folder):
        print("✗ 文件夹不存在：" + folder)
        return 1
    out_root = os.path.abspath(args.out or os.path.join(
        folder, "batch_qc_results"))
    os.makedirs(out_root, exist_ok=True)

    anubis = _load_mod("anubis_qc", "anubis_qc.py")
    exe = args.exe or anubis.find_anubis_exe(EXE_CANDIDATES)
    if not exe:
        print("✗ 找不到 Anubis.exe，请用 --exe 指定。")
        return 1
    print("Anubis.exe : " + exe)
    print("源码目录   : " + CODE)

    obs_files, nav_pool = scan_folder(
        folder, args.no_recursive is False, exclude_dir=out_root)
    print("扫描到观测文件 {} 个，星历候选 {} 个".format(len(obs_files), len(nav_pool)))

    # ---- 输入全面盘点 ----
    inv = scan_inventory(folder, args.no_recursive is False, exclude_dir=out_root)
    print("输入盘点：观测 {}、星历 {}、未识别打混 {}、空文件 {}、重名重复 {}".format(
        len(inv["obs"]), len(inv["nav"]), len(inv["unknown"]),
        len(inv["empty"]), len(inv["dup"])))
    for p, _sz in inv["unknown"]:
        print("  · 未识别文件（已忽略）：" + _rel(p, folder))

    # 解析每个 obs 的元数据、RINEX4 预筛、星历匹配（抽到 _plan_tasks，GUI 与 CLI 共用）
    tasks, skipped = _plan_tasks(anubis, obs_files, nav_pool,
                                 args.download_nav, out_root)
    print("可处理任务 {} 个，跳过 {} 个".format(len(tasks), len(skipped)))
    if args.dry_run:
        for obs, nav, s, y, d in tasks:
            print("  {} {}-{:03d}  nav={}".format(
                s, y, d, os.path.basename(nav) if nav else "无（将无星历跑）"))
        for obs, why in skipped:
            print("  跳过 {} —— {}".format(os.path.basename(obs), why))
        print("[dry-run] 未实际运行。")
        return 0

    # 线程池并行跑（不再 spawn 子进程，确保冻结 exe 下也能跑）
    results, ok, fail, skip = _dispatch(tasks, skipped, out_root, exe, args, inv)
    _build_master(ok, fail, skip, out_root, folder, inv)
    return 0


# ---------------------------------------------------------------------------
# 任务规划（扫描后解析 + 预筛 + 星历匹配；CLI 与 GUI 共用）
# ---------------------------------------------------------------------------
def _plan_tasks(anubis, obs_files, nav_pool, download_nav=False, out_root=None):
    tasks, skipped = [], []
    for obs in obs_files:
        site, year, doy = meta_from_filename(obs)
        if not (site and year and doy):
            try:
                hdr = anubis.read_obs_header(obs)
                if hdr.get("t0"):
                    site = hdr["site"] or site
                    year = hdr["t0"].year
                    doy = hdr["t0"].timetuple().tm_yday
            except Exception:
                pass
        if not (site and year and doy):
            skipped.append((obs, "无法解析站码/年/年积日"))
            continue
        rv, _ = anubis._obs_rinex_version(obs)
        if rv is not None and rv >= 4:
            skipped.append((obs, "RINEX4 不支持"))
            continue
        nav = match_nav(nav_pool, year, doy)
        if nav is None and download_nav:
            nav = _download_nav(anubis, year, doy, out_root)
        tasks.append((obs, nav, site, year, doy))
    return tasks, skipped


def _dispatch(tasks, skipped, out_root, exe, args, inv=None):
    """线程池并行跑 run_one（同进程、多线程——冻结 exe 下没有 python 可 spawn）。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    results, skipped_res = [], []
    for obs, why in skipped:
        skipped_res.append({"station": os.path.basename(obs), "outcome": "SKIP",
                            "note": why, "rc": None, "verdict": "?", "n_imgs": 0,
                            "metrics": {}, "secs": 0})
    todo = []
    for obs, nav, s, y, d in tasks:
        out = os.path.join(out_root, "{}_{}{:03d}".format(s, y, d))
        # 断点续跑：已有成功 result.json 的直接读回，不再重跑
        if (not args.no_resume) and os.path.isfile(
                os.path.join(out, "result.json")):
            try:
                rj = json.load(open(os.path.join(out, "result.json"),
                                    encoding="utf-8"))
                if rj.get("rc") == 0 or rj.get("outcome") in (
                        "OK", "OK_NC", "SKIP_RINEX4"):
                    rj["resumed"] = True
                    results.append(rj)
                    continue
            except Exception:
                pass
        todo.append((obs, nav, s, y, d, out))
    print("本次需实际运行 {} 个，续跑跳过 {} 个".format(len(todo), len(results)))
    t_start = time.time()

    def worker(item):
        obs, nav, s, y, d, out = item
        run_one(obs, nav, out, exe, fmt=args.fmt, ele_cut=args.ele_cut,
                prune=args.prune_images)
        rj = os.path.join(out, "result.json")
        if os.path.isfile(rj):
            try:
                return json.load(open(rj, encoding="utf-8"))
            except Exception:
                pass
        return {"station": "{}_{}{:03d}".format(s, y, d), "outcome": "FAIL",
                "note": "无 result.json", "rc": None, "verdict": "?",
                "n_imgs": 0, "metrics": {}, "secs": 0}

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(worker, it): it for it in todo}
        for fut in as_completed(futs):
            rec = fut.result()
            results.append(rec)
            print("■ {:<14} {} rc={} 图={} 结论={} {:.0f}s {}".format(
                rec.get("station", "?"), rec.get("outcome"),
                rec.get("rc"), rec.get("n_imgs", "-"),
                rec.get("verdict", "-"), rec.get("secs", 0),
                (rec.get("note") or "")[:30]))

    ok = [r for r in results if r.get("outcome") in ("OK", "OK_NC")]
    fail = [r for r in results if r.get("outcome") == "FAIL"]
    skip = skipped_res
    print("\n==== 全部完成：{} 个任务，耗时 {:.0f} 分钟 ====".format(
        len(tasks), (time.time() - t_start) / 60))
    return results, ok, fail, skip


def run_batch(folder, out=None, workers=None, exe=None, fmt="jpg", ele_cut=10,
              prune=False, download_nav=False, recursive=True, resume=True,
              log_cb=None, progress_cb=None, stop_check=None):
    """公共批量入口：扫描 folder → 线程池并行 run_one → 汇总。供 GUI import 调用，
    也可在命令行以 `python batch_qc.py <文件夹>` 的形式使用。

    log_cb(s)               : 单行日志回调（GUI 推到日志框；不传则静默写文件）
    progress_cb(done,total,station,status): 进度回调（station 可能为 None）
    stop_check()            : 返回 True 时尽快停止（GUI 中断按钮用）
    返回 (results, out_root)。
    """
    folder = os.path.abspath(folder)
    if not os.path.isdir(folder):
        if log_cb:
            log_cb("✗ 文件夹不存在：" + folder)
        return [], None
    out_root = os.path.abspath(out or os.path.join(folder, "batch_qc_results"))
    os.makedirs(out_root, exist_ok=True)

    # 预加载核心模块（线程池内走缓存，避免重复 exec 与竞争）
    anubis = _load_mod("anubis_qc", "anubis_qc.py")
    _load_mod("qc_summary", "qc_summary.py")
    _load_mod("data_fetch", "data_fetch.py")
    if not exe:
        exe = anubis.find_anubis_exe(EXE_CANDIDATES)
    if log_cb:
        log_cb("Anubis.exe : " + (exe or "(未找到)"))
        log_cb("源码目录   : " + CODE)

    obs_files, nav_pool = scan_folder(folder, recursive, exclude_dir=out_root)
    if log_cb:
        log_cb("扫描到观测文件 {} 个，星历候选 {} 个".format(
            len(obs_files), len(nav_pool)))

    # ---- 输入全面盘点（打混文件/空文件/重复文件/本工具旧产出）----
    inv = scan_inventory(folder, recursive, exclude_dir=out_root)
    if log_cb:
        log_cb("输入盘点：观测 {}（RINEX3 {} / RINEX2 {}）、星历 {}、"
               "未识别打混文件 {}、空文件 {}、重名重复 {}".format(
                   len(inv["obs"]),
                   sum(1 for o in inv["obs"] if _obs_kind(o[0]) == "obs3"),
                   sum(1 for o in inv["obs"] if _obs_kind(o[0]) == "obs2"),
                   len(inv["nav"]), len(inv["unknown"]),
                   len(inv["empty"]), len(inv["dup"])))
        for p, _sz in inv["unknown"]:
            log_cb("  · 未识别文件（已忽略）：{}".format(_rel(p, folder)))
        for p in inv["empty"]:
            log_cb("  · 空文件（已忽略）：{}".format(_rel(p, folder)))
        for p, _k in inv["dup"]:
            log_cb("  · 重名重复（只处理第一份）：{}".format(_rel(p, folder)))
        for p, why in inv["obs_bad"]:
            log_cb("  · 观测解析失败（已跳过）：{} —— {}".format(
                _rel(p, folder), why))

    tasks, skipped = _plan_tasks(anubis, obs_files, nav_pool,
                                 download_nav, out_root)
    if log_cb:
        log_cb("可处理任务 {} 个，跳过 {} 个".format(len(tasks), len(skipped)))
    if not tasks and not skipped:
        if log_cb:
            log_cb("没有可处理的观测文件；大包里仍会生成输入盘点报告，"
                   "请看『输入文件检查』一节。")
        _build_master([], [], [], out_root, folder, inv)
        return [], out_root

    results, skipped_res = [], []
    for obs, why in skipped:
        skipped_res.append({"station": os.path.basename(obs), "outcome": "SKIP",
                            "note": why, "rc": None, "verdict": "?", "n_imgs": 0,
                            "metrics": {}, "secs": 0})
    todo = []
    for obs, nav, s, y, d in tasks:
        out = os.path.join(out_root, "{}_{}{:03d}".format(s, y, d))
        if resume and os.path.isfile(os.path.join(out, "result.json")):
            try:
                rj = json.load(open(os.path.join(out, "result.json"),
                                    encoding="utf-8"))
                if rj.get("rc") == 0 or rj.get("outcome") in (
                        "OK", "OK_NC", "SKIP_RINEX4"):
                    rj["resumed"] = True
                    results.append(rj)
                    continue
            except Exception:
                pass
        todo.append((obs, nav, s, y, d, out))
    if log_cb:
        log_cb("本次需实际运行 {} 个，续跑跳过 {} 个".format(
            len(todo), len(results)))

    total = len(todo)
    done = 0
    if progress_cb:
        progress_cb(0, total, None, "start")
    if todo:
        workers_n = workers or min(8, os.cpu_count() or 4)
        from concurrent.futures import ThreadPoolExecutor, as_completed

        def worker(item):
            obs, nav, s, y, d, out = item
            tag = "{}_{}{:03d}".format(s, y, d)

            def lg(line, _tag=tag):
                # 加站名前缀：多线程并发时日志交错也能看清是谁在跑
                if log_cb:
                    try:
                        log_cb("[{}] {}".format(_tag, line))
                    except Exception:
                        pass

            try:
                run_one(obs, nav, out, exe, fmt=fmt, ele_cut=ele_cut,
                        prune=prune, log_cb=lg)
            except BaseException:
                # 兜底：绝不让单个任务的异常炸掉整个 as_completed 循环
                # （曾经出现过 fut.result() 抛异常导致批量结果少收一大批）
                import traceback
                lg("worker 未捕获异常：" + traceback.format_exc()[-300:])
            rj = os.path.join(out, "result.json")
            if os.path.isfile(rj):
                try:
                    return json.load(open(rj, encoding="utf-8"))
                except Exception:
                    pass
            return {"station": "{}_{}{:03d}".format(s, y, d), "outcome": "FAIL",
                    "note": "无 result.json", "rc": None, "verdict": "?",
                    "n_imgs": 0, "metrics": {}, "secs": 0}

        with ThreadPoolExecutor(max_workers=workers_n) as ex:
            futs = [ex.submit(worker, it) for it in todo]
            for fut in as_completed(futs):
                if stop_check and stop_check():
                    for f in futs:
                        f.cancel()
                    break
                try:
                    rec = fut.result()
                except BaseException as e:
                    # 保险：单个任务再异常也不中断整轮汇总
                    rec = {"station": "?", "outcome": "FAIL",
                           "note": "worker 异常: {}".format(e), "rc": None,
                           "verdict": "?", "n_imgs": 0, "metrics": {},
                           "secs": 0, "flags": ["检测失败"], "incomplete": True}
                results.append(rec)
                done += 1
                if progress_cb:
                    progress_cb(done, total, rec.get("station"),
                                rec.get("outcome"))

    ok = [r for r in results if r.get("outcome") in ("OK", "OK_NC")]
    fail = [r for r in results if r.get("outcome") == "FAIL"]
    skip = skipped_res
    _build_master(ok, fail, skip, out_root, folder, inv)
    if log_cb:
        log_cb("完成：OK={} FAIL={} SKIP={} → batch_report.html / batch_summary.csv"
               " / 输入文件清单.csv".format(len(ok), len(fail), len(skip)))
    return results, out_root


def _download_nav(anubis, year, doy, out_root):
    """联网补 BRDC 星历（需要 data_fetch + 网络）。失败返回 None。"""
    try:
        df = _load_mod("data_fetch", "data_fetch.py")
        hit = df._brdc_nav_hit(year, doy)
        if not hit:
            return None
        dest = os.path.join(out_root, "_nav_cache", hit[1])
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        p = df.download_file(hit[2], dest, log=lambda s: None)
        return p if p and os.path.isfile(p) else None
    except Exception as e:
        print("  ! 下载星历失败 {}: {}".format(year, doy, e))
        return None


# ---------------------------------------------------------------------------
# 汇总：总表 CSV + 对比分析 HTML（内嵌图）
# ---------------------------------------------------------------------------
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False
SYS_ORDER = ("GPS", "BDS", "GAL", "GLO")
SYS_COLOR = {"GPS": "#2563EB", "BDS": "#DC2626", "GAL": "#16A34A",
             "GLO": "#D97706"}


def _fig_b64(fig):
    import io
    buf = io.BytesIO()
    fig.savefig(buf, dpi=150, bbox_inches="tight")
    plt.close(fig)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(
        "ascii")


def _box(data_per_sys, title, ylabel):
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    labels, vals, cols = [], [], []
    for s in SYS_ORDER:
        v = [x for x in data_per_sys.get(s, []) if x is not None]
        if not v:
            continue
        labels.append(s)
        vals.append(v)
        cols.append(SYS_COLOR[s])
    if not vals:
        plt.close(fig)
        return None
    ax.boxplot(vals, patch_artist=True,
               boxprops=dict(facecolor="#eef3f8", color="#888"),
               medianprops=dict(color="#c0392b"))
    ax.set_xticks(range(len(labels)))
    ax.set_xticklabels(labels)
    ax.set_ylabel(ylabel)
    ax.set_title(title)
    ax.spines[["top", "right"]].set_visible(False)
    return _fig_b64(fig)


def _hist(vals, title, xlabel):
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    if not vals:
        plt.close(fig)
        return None
    ax.hist(vals, bins=max(5, min(30, len(vals) // 3)), color="#3498db",
            edgecolor="white")
    ax.axvline(90, ls="--", color="#c0392b", lw=1)
    ax.set_xlabel(xlabel)
    ax.set_ylabel("测站数")
    ax.set_title(title)
    ax.spines[["top", "right"]].set_visible(False)
    return _fig_b64(fig)


def _scatter(rows):
    fig, ax = plt.subplots(figsize=(7.5, 4.6))
    plotted = False
    cmap = {"ok": "#27ae60", "warn": "#e67e22", "bad": "#c0392b", "?": "#95a5a6"}
    for v in ("ok", "warn", "bad", "?"):
        xs, ys = [], []
        for r in rows:
            if r.get("verdict") != v:
                continue
            mt = r.get("metrics", {})
            m = mt.get("_total", {})
            cs_vals = [mt.get(s, {}).get("cs_per_1k") for s in SYS_ORDER
                       if mt.get(s, {}).get("cs_per_1k") is not None]
            cs = max(cs_vals) if cs_vals else None
            if m.get("ratio") is not None and cs is not None:
                xs.append(m["ratio"])
                ys.append(cs)
        if xs:
            ax.scatter(xs, ys, s=18, alpha=0.7, color=cmap[v], label=v)
            plotted = True
    if not plotted:
        plt.close(fig)
        return None
    ax.set_xlabel("最佳系统完整率 %")
    ax.set_ylabel("周跳 / 千历元")
    ax.set_title("完整率 vs 周跳（颜色=质量结论）")
    ax.legend(fontsize=8)
    ax.spines[["top", "right"]].set_visible(False)
    return _fig_b64(fig)


def _write_inventory_csv(inv, src_folder, out_root):
    """把输入盘点写成《输入文件清单.csv》：认出了什么、打混的文件、缺星历的站。"""
    if not inv:
        return None
    nav_days = {(y, d) for _p, y, d, _s in inv.get("nav", []) if y and d}
    path = os.path.join(out_root, "输入文件清单.csv")
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["文件", "类别", "大小KB", "测站", "年", "年积日",
                    "处理", "备注"])
        for p, site, year, doy, size in inv.get("obs", []):
            w.writerow([_rel(p, src_folder),
                        "观测-" + _obs_kind(p), _kb(size), site, year,
                        "{:03d}".format(doy), "已处理",
                        "星历" + ("匹配" if (year, doy) in nav_days
                                  else "缺失（缺星历跑，图会少）")])
        for p, why in inv.get("obs_bad", []):
            w.writerow([_rel(p, src_folder), "观测-?", _kb(
                os.path.getsize(p) if os.path.isfile(p) else 0),
                "", "", "", "跳过", why])
        for p, y, d, size in inv.get("nav", []):
            w.writerow([_rel(p, src_folder), "星历", _kb(size), "", y or "",
                        "{:03d}".format(d) if d else "",
                        "参与匹配" if (y and d) else "日期解析失败，未参与匹配",
                        ""])
        for p, size in inv.get("unknown", []):
            w.writerow([_rel(p, src_folder), "未识别（打混文件）", _kb(size),
                        "", "", "", "忽略",
                        "不是 RINEX 观测/星历，已跳过"])
        for p in inv.get("empty", []):
            w.writerow([_rel(p, src_folder), "空文件", 0, "", "", "", "忽略",
                        "0 字节，已跳过"])
        for p, keep in inv.get("dup", []):
            w.writerow([_rel(p, src_folder), "重复文件", _kb(
                os.path.getsize(p) if os.path.isfile(p) else 0),
                "", "", "", "忽略",
                "与 {} 逻辑重名，只处理第一份".format(_rel(keep, src_folder))])
        for p in inv.get("selfout", []):
            w.writerow([_rel(p, src_folder), "本工具旧产出", _kb(
                os.path.getsize(p) if os.path.isfile(p) else 0),
                "", "", "", "忽略", "上次运行的结果文件"])
    return path


def _build_master(ok, fail, skip, out_root, src_folder, inv=None):
    # ---- 总表 CSV（成功/失败/跳过全计入，附数据不全标注）----
    csv_path = os.path.join(out_root, "batch_summary.csv")
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        head = (["站码", "年", "年积日", "结论", "数据不全标注", "图数", "rc",
                 "obs类型", "有星历"]
                + ["总期望", "总实际", "总完整率%"])
        for s in SYS_ORDER:
            head += ["{}_完整率%".format(s), "{}_周跳".format(s),
                     "{}_周跳/千历元".format(s), "{}_MP1(m)".format(s),
                     "{}_>30°%".format(s), "{}_SNR".format(s),
                     "{}_弧段".format(s)]
        head += ["说明", "结果目录"]
        w.writerow(head)
        for r in ok:
            mt = r.get("metrics", {})
            tot = mt.get("_total", {})
            row = [r.get("station"), r.get("year"), r.get("doy"),
                   r.get("verdict"), "；".join(r.get("flags") or []),
                   r.get("n_imgs"), r.get("rc"),
                   r.get("obs_kind"), ("是" if r.get("nav_kind") == "nav" else "否"),
                   tot.get("expt"), tot.get("have"), tot.get("ratio")]
            for s in SYS_ORDER:
                x = mt.get(s, {})
                row += [x.get("ratio"), x.get("cs_total"), x.get("cs_per_1k"),
                        x.get("mp1"), x.get("ele30"), x.get("snr"),
                        x.get("arcs")]
            row += [r.get("note", ""), os.path.basename(r.get("out", ""))]
            w.writerow(row)
        for r in fail + skip:
            w.writerow([r.get("station"), r.get("year"), r.get("doy"),
                        r.get("verdict", "—"), "；".join(r.get("flags") or []),
                        r.get("n_imgs", 0), r.get("rc"), "", "",
                        None, None, None]
                       + [None] * (7 * len(SYS_ORDER))
                       + [r.get("note", ""), ""])

    # ---- 数据准备 ----
    ratio_per, mp1_per = {s: [] for s in SYS_ORDER}, {s: [] for s in SYS_ORDER}
    all_ratio = []
    scatter_rows = []
    for r in ok:
        mt = r.get("metrics", {})
        tot = mt.get("_total", {})
        if tot.get("ratio") is not None:
            all_ratio.append(tot["ratio"])
            scatter_rows.append(r)
        for s in SYS_ORDER:
            x = mt.get(s, {})
            if x.get("ratio") is not None:
                ratio_per[s].append(x["ratio"])
            if x.get("mp1") is not None:
                mp1_per[s].append(x["mp1"])

    # ---- 图 ----
    charts = {}
    charts["verdict"] = None   # 兜底：没有成功站时也不报错
    from collections import Counter
    vc = Counter(r.get("verdict") for r in ok)
    if vc:
        fig, ax = plt.subplots(figsize=(6.5, 4.0))
        order = ["ok", "warn", "bad", "?"]
        labels = [o for o in order if vc.get(o)]
        vals = [vc[o] for o in labels]
        cols = {"ok": "#27ae60", "warn": "#e67e22", "bad": "#c0392b",
                "?": "#95a5a6"}
        ax.bar([{"ok": "优", "warn": "一般", "bad": "偏差", "?": "未知"}[l]
                for l in labels], vals,
               color=[cols[l] for l in labels])
        for i, v in enumerate(vals):
            ax.text(i, v + max(vals) * 0.02, str(v), ha="center", fontsize=10)
        ax.set_ylabel("测站数")
        ax.set_title("各质量结论测站数（共 {} 个）".format(len(ok)))
        ax.spines[["top", "right"]].set_visible(False)
        charts["verdict"] = _fig_b64(fig)
    charts["ratio"] = _box(ratio_per, "各系统完整率分布（箱线图）", "完整率 %")
    charts["mp1"] = _box(mp1_per, "各系统 MP1 多路径分布（箱线图）", "MP1 (m)")
    charts["hist"] = _hist(all_ratio, "整体完整率分布直方图", "最佳系统完整率 %")
    charts["scatter"] = _scatter(scatter_rows)

    # ---- 排名 ----
    def _score(r):
        mt = r.get("metrics", {})
        tot = mt.get("_total", {})
        s = 0.0
        if tot.get("ratio") is not None:
            s += tot["ratio"]
        for s_ in SYS_ORDER:
            x = mt.get(s_, {})
            if x.get("cs_per_1k") is not None:
                s -= min(x["cs_per_1k"], 1000) / 100.0
            if x.get("mp1") is not None:
                s -= x["mp1"] * 5
        return s
    ranked = sorted(ok, key=_score, reverse=True)

    def _esc(s):
        return (str(s).replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;"))

    def _link(r):
        h = r.get("summary_html")
        if h and os.path.isfile(h):
            return '<a href="{}">打开小报告</a>'.format(_rel(h, out_root))
        o = r.get("out")
        if o and os.path.isdir(o):
            return '<a href="{}">结果目录</a>'.format(_rel(o, out_root))
        return "—"

    VNAME = {"ok": "优", "warn": "一般", "bad": "偏差", "?": "未知"}

    def _row_html(r):
        mt = r.get("metrics", {})
        tot = mt.get("_total", {})
        ratio = ("%.1f" % tot["ratio"]) if tot.get("ratio") is not None else "—"
        flags = "；".join(r.get("flags") or []) or "—"
        return (f'<tr><td>{_esc(r.get("station"))}</td><td>{r.get("year")}</td>'
                f'<td>{r.get("doy")}</td>'
                f'<td class="{r.get("verdict") or "?"}">'
                f'{VNAME.get(r.get("verdict"), r.get("verdict") or "—")}</td>'
                f'<td class="flag">{_esc(flags)}</td><td>{ratio}</td>'
                f'<td>{int(tot.get("expt") or 0)}</td>'
                f'<td>{int(tot.get("have") or 0)}</td><td>{_link(r)}</td></tr>')

    best = "".join(_row_html(r) for r in ranked[:10])
    worst = "".join(_row_html(r) for r in ranked[-10:][::-1])

    # 异常站（bad 结论）
    bad_rows = "".join(_row_html(r) for r in ok
                       if r.get("verdict") == "bad")

    # 数据不全 / 待关注（含失败与跳过）
    flagged = [r for r in (ok + fail + skip)
               if r.get("incomplete") or r.get("outcome") in ("FAIL", "SKIP")]
    flag_rows = "".join(_row_html(r) for r in flagged)

    # 失败 / 跳过明细（含原因）
    fs_rows = "".join(
        f'<tr><td>{_esc(r.get("station"))}</td>'
        f'<td>{_esc(r.get("outcome"))}</td><td>{r.get("rc")}</td>'
        f'<td class="small">{_esc((r.get("note") or "")[:80])}</td>'
        f'<td>{_link(r)}</td></tr>'
        for r in (fail + skip))

    # ---- 输入盘点（打混文件 / 缺星历 / 空文件 / 重复）----
    inv = inv or {}
    nav_days = {(y, d) for _p, y, d, _s in inv.get("nav", []) if y and d}
    nav_first = {}
    for p, y, d, _s in inv.get("nav", []):
        if y and d and (y, d) not in nav_first:
            nav_first[(y, d)] = os.path.basename(p)
    n_obs3 = sum(1 for o in inv.get("obs", []) if _obs_kind(o[0]) == "obs3")
    n_obs2 = sum(1 for o in inv.get("obs", []) if _obs_kind(o[0]) == "obs2")
    n_nav_ok = sum(1 for o in inv.get("obs", []) if (o[2], o[3]) in nav_days)
    n_nav_miss = len(inv.get("obs", [])) - n_nav_ok

    unk_rows = "".join(
        f'<tr><td class="small">{_esc(_rel(p, src_folder))}</td>'
        f'<td>{_kb(sz)}</td><td class="small">不是 RINEX 观测/星历，已跳过</td></tr>'
        for p, sz in inv.get("unknown", []))
    bad_rows2 = "".join(
        f'<tr><td class="small">{_esc(_rel(p, src_folder))}</td>'
        f'<td class="small">{_esc(why)}</td></tr>'
        for p, why in inv.get("obs_bad", []))
    empty_rows = "".join(
        f'<tr><td class="small">{_esc(_rel(p, src_folder))}</td></tr>'
        for p in inv.get("empty", []))
    dup_rows = "".join(
        f'<tr><td class="small">{_esc(_rel(p, src_folder))}</td>'
        f'<td class="small">与 {_esc(_rel(k, src_folder))} 逻辑重名，'
        f'只处理第一份</td></tr>'
        for p, k in inv.get("dup", []))
    navmatch_rows = "".join(
        ('<tr><td>{}</td><td>{}-{:03d}</td>'
         '<td class="small">{}</td><td>{}</td></tr>').format(
            _esc(site), year, doy, _esc(os.path.basename(p)),
            _esc(nav_first[(year, doy)]) if (year, doy) in nav_first
            else '<span class="flag">缺（本地无该日星历）</span>')
        for p, site, year, doy, _sz in inv.get("obs", []))

    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    n_ok = len(ok)
    n_fail = len(fail)
    n_skip = len(skip)
    n_inc = sum(1 for r in ok if r.get("incomplete"))
    n_all = n_ok + n_fail + n_skip

    def _img(b64, cap):
        return ('<div class="card"><div class="cap">{}</div>'
                '<img src="{}"></div>'.format(cap, b64)) if b64 else ""

    # 大包目录结构示例（用前两个真实测站目录演示）
    _demo = [r for r in (ok + fail)[:2]]
    tree_lines = [f"质量检测大包（本目录：{os.path.basename(out_root)}）"]
    if _demo:
        for i, r in enumerate(_demo):
            branch = "├─" if i < len(_demo) - 1 else "└─"
            cont = "│  " if i < len(_demo) - 1 else "   "
            tree_lines.append(f"{branch} {r.get('station')}_{r.get('year')}"
                              f"{int(r.get('doy') or 0):03d}/"
                              f"               每站一个小文件夹（各自的数据）")
            tree_lines.append(f"{cont}  ├─ {r.get('station')}_数据质量总结.html"
                              f"        ← 该站的小结果分析")
            tree_lines.append(f"{cont}  ├─ *_qc_summary.csv + 7 张质量图"
                              f" + .xtr 原始报告")
            tree_lines.append(f"{cont}  └─ result.json / batch_one.log"
                              f"        机器可读结果 + 运行日志")
        tree_lines.append("├─ …（其余每个测站一个同样结构的小文件夹）")
    else:
        tree_lines.append("├─ <测站>_<年年积日>/          每个测站一个小文件夹")
        tree_lines.append("│    └─ <测站>_数据质量总结.html  该站的小结果分析")
    tree_lines += [
        "├─ batch_summary.csv            总表（逐系统指标 + 数据不全标注）",
        "├─ 输入文件清单.csv             输入盘点（认出了什么/打混文件/缺星历站）",
        "└─ batch_report.html            本文件 = 总结果分析",
    ]
    tree_html = '<div class="tree">{}</div>'.format(
        "\n".join(tree_lines).replace("&", "&amp;").replace("<", "&lt;")
        .replace(">", "&gt;"))

    H = []
    A = H.append
    A('<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">')
    A("<title>批量数据质量对比分析报告</title><style>")
    A("""
 body{font-family:"Microsoft YaHei","微软雅黑",sans-serif;background:#f5f7fa;
 color:#2c3e50;max-width:1080px;margin:24px auto;padding:0 20px 48px;}
 h1{font-size:22px;border-bottom:3px solid #3498db;padding-bottom:10px;}
 h2{font-size:17px;color:#2980b9;margin-top:30px;border-left:4px solid #3498db;
 padding-left:10px;}
 .card{background:#fff;border:1px solid #e1e8ed;border-radius:8px;
 padding:16px 20px;margin:12px 0;}
 .ok{color:#27ae60;font-weight:bold;} .warn{color:#e67e22;font-weight:bold;}
 .bad{color:#c0392b;font-weight:bold;} .flag{color:#c0392b;font-weight:bold;}
 table{border-collapse:collapse;width:100%;margin:8px 0;font-size:13px;}
 th,td{border:1px solid #dfe6ec;padding:6px 8px;text-align:center;}
 th{background:#eef3f8;} img{max-width:100%;border:1px solid #ddd;
 border-radius:6px;margin:8px 0;} .cap{font-size:13px;color:#555;margin-bottom:6px;}
 .small{color:#7f8c8d;font-size:13px;}
 .tree{background:#fff;border:1px dashed #c9d6df;border-radius:6px;
 padding:10px 14px;font-family:Consolas,"Courier New",monospace;
 font-size:12.5px;white-space:pre;margin:8px 0;overflow-x:auto;}
 a{color:#2980b9;}
</style></head><body>""")
    A("<h1>批量 Anubis 数据质量对比分析报告（大包）</h1>")
    A(f'<p class="small">数据来源：{_esc(src_folder)} ｜ 工具：Anubis 2.3.0 + '
      f'batch_qc.py ｜ 生成：{now}</p>')
    A(f'<div class="card"><ul>'
      f'<li>共盘点 <b>{n_all}</b> 个观测文件：成功 <b>{n_ok}</b>、'
      f'失败 <b>{n_fail}</b>、跳过 <b>{n_skip}</b>；其中带数据不全标注的 '
      f'<b>{n_inc}</b> 个。</li>'
      f'<li>成功率 {100.0 * n_ok / max(1, n_ok + n_fail):.1f}%；'
      f'每个测站一个<b>小文件夹</b>，各自的小结果分析'
      f'（<i>&lt;站码&gt;_数据质量总结.html</i>）就在里面；'
      f'本文件（总结果分析）放在大包根目录。</li>'
      f'<li>输入里打混的文件、缺星历的站、空/重复文件，见下面'
      f'「二、输入文件检查」和《输入文件清单.csv》。</li>'
      f'</ul></div>')
    A("<h2>目录结构（大包 → 小文件夹）</h2>" + tree_html)

    A("<h2>一、结果总览（全部测站，含失败/跳过）</h2>")
    A('<div class="card"><table><tr><th>站码</th><th>年</th><th>年积日</th>'
      '<th>结论</th><th>数据不全标注</th><th>完整率%</th><th>期望</th>'
      '<th>实际</th><th>小报告</th></tr>')
    A("".join(_row_html(r) for r in (ok + fail + skip)) or
      '<tr><td colspan="9" class="small">没有可处理的观测文件</td></tr>')
    A("</table></div>")

    A("<h2>二、输入文件检查（打混文件 / 缺星历检索结果）</h2>")
    A('<div class="card"><table><tr><th>项目</th><th>数量</th><th>说明</th></tr>'
      f'<tr><td>观测文件</td><td>{len(inv.get("obs", []))}</td>'
      f'<td class="small">RINEX3 {n_obs3} 个 / RINEX2 {n_obs2} 个</td></tr>'
      f'<tr><td>星历文件</td><td>{len(inv.get("nav", []))}</td>'
      f'<td class="small">覆盖 {len(nav_days)} 个日期</td></tr>'
      f'<tr><td>有星历的观测</td><td>{n_nav_ok}</td>'
      f'<td class="small">能出完整率/天空图等全套图</td></tr>'
      f'<tr><td class="flag">缺星历的观测</td><td class="flag">{n_nav_miss}</td>'
      f'<td class="small">本地缺同日期广播星历（只出多路径/信噪比类图，'
      f'或在界面上勾「缺星历时联网补 BRDC」）</td></tr>'
      f'<tr><td>未识别（打混）文件</td><td>{len(inv.get("unknown", []))}</td>'
      f'<td class="small">非 RINEX 文件，已忽略，清单见下表</td></tr>'
      f'<tr><td>解析失败观测</td><td>{len(inv.get("obs_bad", []))}</td>'
      f'<td class="small">站码/日期认不出，已跳过</td></tr>'
      f'<tr><td>空文件</td><td>{len(inv.get("empty", []))}</td>'
      f'<td class="small">0 字节，已忽略</td></tr>'
      f'<tr><td>重名重复文件</td><td>{len(inv.get("dup", []))}</td>'
      f'<td class="small">只处理第一份，其余忽略</td></tr>'
      f'<tr><td>子目录</td><td>{len(inv.get("subdirs", []))}</td>'
      f'<td class="small">递归扫描时列出</td></tr>'
      "</table></div>")
    if unk_rows:
        A('<div class="card"><b>未识别（打混）文件清单</b>'
          '<table><tr><th>文件</th><th>大小KB</th><th>处理</th></tr>'
          + unk_rows + "</table></div>")
    if navmatch_rows:
        A('<div class="card"><b>每个观测的星历匹配情况</b>'
          '<table><tr><th>站码</th><th>年-年积日</th><th>观测文件</th>'
          '<th>匹配到的星历</th></tr>' + navmatch_rows + "</table>"
          '<div class="small">标红=本地缺该日星历。</div></div>')
    if bad_rows2:
        A('<div class="card"><b>解析失败的观测（已跳过）</b>'
          '<table><tr><th>文件</th><th>原因</th></tr>' + bad_rows2 +
          "</table></div>")
    if empty_rows or dup_rows:
        A('<div class="card"><b>空文件 / 重名重复（已忽略）</b>'
          '<table><tr><th>文件</th><th>说明</th></tr>' + empty_rows +
          dup_rows + "</table></div>")

    A("<h2>三、质量结论分布</h2>" +
      _img(charts["verdict"], ""))
    A('<h2>四、各系统完整率对比</h2>' + _img(charts["ratio"], "") +
      '<div class="small">箱线图：每根竖线是该系统所有测站完整率的分布，'
      '箱体=四分位，红线=中位数。越靠上越好。</div>')
    A('<h2>五、各系统多路径（MP1）对比</h2>' + _img(charts["mp1"], "") +
      '<div class="small">MP1 越小越好，一般 &lt;0.6 m 算正常；'
      '北斗 GEO 星天然偏高属正常。</div>')
    A('<h2>六、整体完整率直方图</h2>' + _img(charts["hist"], "") +
      '<div class="small">虚线=90% 参考线，低于此值的站建议重点排查。</div>')
    A('<h2>七、完整率 vs 周跳</h2>' + _img(charts["scatter"], "") +
      '<div class="small">右下角（完整率高、周跳少）质量最好；'
      '左上角（完整率低、周跳多）需警惕。</div>')

    A('<h2>八、质量最好的 10 个测站</h2><div class="card"><table>'
      '<tr><th>站码</th><th>年</th><th>年积日</th><th>结论</th>'
      '<th>数据不全标注</th><th>完整率%</th><th>期望</th><th>实际</th>'
      '<th>小报告</th></tr>' + best + "</table></div>")
    A('<h2>九、质量最差的 10 个测站</h2><div class="card"><table>'
      '<tr><th>站码</th><th>年</th><th>年积日</th><th>结论</th>'
      '<th>数据不全标注</th><th>完整率%</th><th>期望</th><th>实际</th>'
      '<th>小报告</th></tr>' + worst + "</table></div>")

    A('<h2>十、数据不全 / 待关注清单</h2><div class="card"><table>'
      '<tr><th>站码</th><th>年</th><th>年积日</th><th>结论</th>'
      '<th>数据不全标注</th><th>完整率%</th><th>期望</th><th>实际</th>'
      '<th>小报告</th></tr>' + (flag_rows or
      '<tr><td colspan="9" class="small">无——所有测站数据齐全且质量正常</td>'
      '</tr>') + "</table>"
      '<div class="small">「缺广播星历」=本地没有同日期的星历文件'
      '（出的图会偏少）；「完整率过低/时段不足」=观测本身缺得比较多；'
      '「质量异常」=自动判定偏差，建议打开小报告细看。</div></div>')

    A('<h2>十一、质量异常站清单（结论=偏差）</h2><div class="card"><table>'
      '<tr><th>站码</th><th>年</th><th>年积日</th><th>结论</th>'
      '<th>数据不全标注</th><th>完整率%</th><th>期望</th><th>实际</th>'
      '<th>小报告</th></tr>' + (bad_rows or
      '<tr><td colspan="9" class="small">无（没有判定为"偏差"的站）</td>'
      '</tr>') + "</table>"
      '<div class="small">以上为自动判定，建议结合各站独立总结 HTML '
      '的具体提醒进一步确认。</div></div>')

    A('<h2>十二、处理失败与跳过的文件</h2><div class="card"><table>'
      '<tr><th>站码/文件</th><th>结果</th><th>rc</th><th>原因</th>'
      '<th>小报告</th></tr>' + (fs_rows or
      '<tr><td colspan="5" class="small">无</td></tr>') + "</table>"
      '<div class="small">失败多为数据本身问题（缺星历导致不出图、'
      '观测文件损坏、RINEX 不规范、RINEX4 不支持等），并非软件故障。</div></div>')

    A('<p class="small">总表：batch_summary.csv（含每个测站逐系统完整率/'
      '周跳/多路径/高度角/信噪比 + 数据不全标注）；'
      '输入盘点：输入文件清单.csv。</p>')
    A("</body></html>")

    out_html = os.path.join(out_root, "batch_report.html")
    with open(out_html, "w", encoding="utf-8") as f:
        f.write("\n".join(H))
    inv_csv = _write_inventory_csv(inv, src_folder, out_root) if inv else None
    print("总表   : " + csv_path)
    if inv_csv:
        print("清单   : " + inv_csv)
    print("报告   : " + out_html)
    return out_html

# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(
        description="大批量 Anubis 质量检测 + 对比分析")
    ap.add_argument("folder", nargs="?", help="含观测文件的文件夹")
    ap.add_argument("--one", nargs=3, metavar=("OBS", "NAV", "OUT"),
                    help="单文件处理模式（内部调用）")
    ap.add_argument("--out", help="结果根目录（默认 <文件夹>/batch_qc_results）")
    ap.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 4),
                    help="并发数（默认 min(8, CPU核数)）")
    ap.add_argument("--exe", help="Anubis.exe 路径（默认自动探测）")
    ap.add_argument("--fmt", default="jpg",
                    help="图片格式 png/jpg/svg/pdf（默认 jpg）")
    ap.add_argument("--ele-cut", type=float, default=10, help="截止高度角")
    ap.add_argument("--no-resume", action="store_true",
                    help="强制重跑（忽略已完成的 result.json）")
    ap.add_argument("--prune-images", action="store_true",
                    help="跑完删掉独立图片（总结 HTML 已内嵌，省磁盘）")
    ap.add_argument("--download-nav", action="store_true",
                    help="本地找不到星历时联网补 BRDC（需网络）")
    ap.add_argument("--no-recursive", action="store_true",
                    help="不递归子目录（只扫最上层）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只列出将处理的文件，不实际运行")
    a = ap.parse_args()

    if a.one:
        obs, nav, out = a.one
        global ANUBIS_EXE
        ANUBIS_EXE = a.exe
        if not ANUBIS_EXE:
            anubis = _load_mod("anubis_qc", "anubis_qc.py")
            ANUBIS_EXE = anubis.find_anubis_exe(EXE_CANDIDATES)
        return run_one(obs, (nav or None), out, a)

    if not a.folder:
        ap.print_help()
        return 1
    return main_batch(a.folder, a)


if __name__ == "__main__":
    sys.exit(main())
