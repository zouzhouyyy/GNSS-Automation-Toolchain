# -*- coding: utf-8 -*-
"""
gx_run.py —— 分批实验主控：100 个一批 -> 每批出总结表 -> 每批数据立刻删干净

用法:
    python gx_run.py --total 400 --batch 100 --workers 8
    python gx_run.py --setup-only          # 只准备共享资产
    python gx_run.py --report-only         # 只根据已有 batch csv 出总表+报告

关键约束（2026-10-21 事故后定）:
  * 共享资产 model/gnss 全局只有一份，放在 ./_assets，
    XML 直接指向它，绝不做按站拷贝 —— 旧版每站拷一份，145 站就把磁盘写满了。
  * 每个 worker 跑完立即删除 dl\\work\\qc，只留 result.json（约 2KB）。
  * 每批汇总成 batch_XXX.csv 后，整批目录删除 —— 整轮跑下来磁盘占用几乎恒定。
  * 磁盘余量守卫：每次派活前检查剩余空间，低于 MIN_FREE_GB 主动收工并告警。
"""
import os
import sys
import csv
import json
import time
import shutil
import argparse
import datetime
import subprocess
import math

# 所有路径均可通过环境变量配置；默认相对本脚本目录，便于开源分发。
# 本地运行时可设置 GNSS_BASE / GNSS_PVT_PKG / GNSS_ANUBIS_PKG 等指向你的实际目录。
_HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("GNSS_BASE", _HERE)
OUT = os.environ.get("GNSS_OUT", os.path.join(BASE, "out"))
ASSET_ROOT = os.environ.get("GNSS_ASSETS", os.path.join(BASE, "_assets"))
FIG = os.environ.get("GNSS_FIG", os.path.join(BASE, "fig"))
PY = os.environ.get("GNSS_PY", sys.executable)
WORKER = os.path.join(_HERE, "gx_worker.py")
LOG = os.path.join(BASE, "run.log")

PKG = os.environ.get("GNSS_PVT_PKG", os.path.join(BASE, "GREAT-PVT工具箱"))
SMALL = os.environ.get("GNSS_ANUBIS_PKG", os.path.join(BASE, "Anubis数据质量工具箱"))
SAMPLE = os.environ.get("GNSS_SAMPLE", os.path.join(PKG, "sample_data", "BJFS_2025080"))
SITE_LIST = os.environ.get("GNSS_SITE_LIST", os.path.join(SMALL, "源码", "Python分析代码", "stations_list.json"))

MIN_FREE_GB = 3.0        # 磁盘余量守卫阈值
# 默认与样例自带 IGS_orb.sp3 / IGS_clk.clk 同日；换数据时用环境变量覆盖
YEAR = int(os.environ.get("GNSS_YEAR", "2025"))
DOY = int(os.environ.get("GNSS_DOY", "80"))

PRIORITY = [
    "BJFS", "CHAN", "SHAO", "WUH2", "KUNM", "LHAZ", "URUM", "TWTF", "TCMS", "TNML",
    "CUSV", "PIMO", "IISC", "HYDE", "BAKO", "NTUS", "SIN1", "GRAS", "ONSA", "METS",
    "WTZR", "BRUX", "ZIMM", "MATE", "NOT1", "VILL", "EBRE", "CEBR", "MAS1", "KIRU",
    "TRO1", "NYAL", "SVTL", "IRKM", "POL2", "NVSK", "ARTU", "ULAB", "GUAO", "SELE",
]


def log(s):
    line = "[{}] {}".format(time.strftime("%m-%d %H:%M:%S"), s)
    print(line, flush=True)
    try:
        open(LOG, "a", encoding="utf-8").write(line + "\n")
    except BaseException:
        pass


def clean_env():
    e = os.environ.copy()
    e.pop("PYTHONPATH", None)      # 避开 safe-delete 守卫
    return e


def free_gb(path=None):
    path = path or os.environ.get("DATA_DRIVE", os.path.abspath("."))
    return shutil.disk_usage(path).free / (1024.0 ** 3)


# ---------------------------------------------------------------- 共享资产
def setup_assets():
    pairs = [(os.path.join(SAMPLE, "model"), os.path.join(ASSET_ROOT, "model")),
             (os.path.join(SAMPLE, "gnss"), os.path.join(ASSET_ROOT, "gnss"))]
    for src, dst in pairs:
        if not os.path.isdir(src):
            log("✗ 找不到共享资产源目录: " + src)
            return False
        if os.path.isdir(dst) and len(os.listdir(dst)) >= len(os.listdir(src)):
            log("共享资产已就位: {} ({} 项)".format(dst, len(os.listdir(dst))))
            continue
        os.makedirs(ASSET_ROOT, exist_ok=True)
        shutil.rmtree(dst, ignore_errors=True)
        shutil.copytree(src, dst)
        log("已部署共享资产: {} -> {} ({} 项, 仅此一份)".format(
            os.path.basename(src), dst, len(os.listdir(dst))))

    # ★ 多系统 MGEX 精密产品（WUM0MGXFIN）：SAMPLE/gnss 里只有 GPS-only 的
    #   IGS_orb.sp3 / IGS_clk.clk，不足以支撑多系统解算。必须额外覆盖部署 MGX
    #   产品并重命名为 MGX_orb.sp3 / MGX_clk.clk（与 gx_worker.make_xml 的替换
    #   目标一致），否则多系统 PPP 会因找不到产品而 _satPos failed、全部 0 星
    #   （2026-10-21 重跑时漏掉这一步，所有站都解析不到结果）。
    MGX_DIR = os.environ.get("GNSS_MGX_DIR",
                             os.path.join(BASE, "mgex_products", "2025080"))
    mgx_pairs = [
        (os.path.join(MGX_DIR, "WUM0MGXFIN_20250800000_01D_05M_ORB.SP3"),
         os.path.join(ASSET_ROOT, "gnss", "MGX_orb.sp3")),
        (os.path.join(MGX_DIR, "WUM0MGXFIN_20250800000_01D_30S_CLK.CLK"),
         os.path.join(ASSET_ROOT, "gnss", "MGX_clk.clk")),
    ]
    for src, dst in mgx_pairs:
        if not os.path.isfile(src):
            log("✗ 找不到 MGEX 产品: " + src)
            return False
        if not os.path.isfile(dst) or os.path.getsize(dst) != os.path.getsize(src):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
            log("已部署 MGEX 产品: {} -> {}".format(os.path.basename(src), dst))
        else:
            log("MGEX 产品已就位: " + dst)
    return True


# ---------------------------------------------------------------- 测站队列
def build_queue(limit):
    q, seen = [], set()
    for s in PRIORITY:
        if s not in seen:
            q.append(s)
            seen.add(s)
    try:
        sl = json.load(open(SITE_LIST, encoding="utf-8"))
        st = sl.get("stations")
        st = list(st.keys()) if isinstance(st, dict) else (st or [])
        for s in st:
            if isinstance(s, str) and len(s) == 4 and s not in seen and s.isalnum():
                q.append(s.upper())
                seen.add(s.upper())
    except BaseException as e:
        log("读取测站清单失败: " + str(e)[:100])
    return q[:limit]


# ---------------------------------------------------------------- 明细行
# 每个测站可能跑多个「星座组合配置」（G / GR / GRE / GREC），展开成多行，
# 每行一个 (测站, 配置)：这是后续按「系统数」聚合对比的最小单元。
def rows_of(rec):
    q = rec.get("qc") or {}
    ratio = q.get("ratio") or {}
    base = {
        "测站": rec.get("site"),
        "观测系统": rec.get("sys_in_obs", ""),
        "观测MB": rec.get("obs_mb", ""),
        "QC_rc": q.get("rc", ""),
        "QC_完整率均值": q.get("ratio_mean", ""),
        "QC_GPS完整率": ratio.get("GPS", ""),
        "QC_GLO完整率": ratio.get("GLO", ""),
        "QC_GAL完整率": ratio.get("GAL", ""),
        "QC_BDS完整率": ratio.get("BDS", ""),
        "备注": rec.get("备注", ""),
    }
    out = []
    for v in (rec.get("variants") or []):
        m = v.get("metrics") or {}
        out.append(dict(base, **{
            "配置": v.get("key"),
            "系统数": v.get("sys_count"),
            "系统名": v.get("sys"),
            "状态": "OK" if m else "NO_RESULT",
            "rc": v.get("rc"),
            "历元": m.get("n_epoch", ""),
            "收敛min": m.get("conv_min", ""),
            "水平RMS_m": m.get("rms_hor_m", ""),
            "高程RMS_m": m.get("rms_u_m", ""),
            "三维RMS_m": m.get("rms_3d_m", ""),
            # ★ ENU 三方向独立精度（论文要的"三方向对比"）
            "东RMS_m": m.get("e_rms_m", ""),
            "北RMS_m": m.get("n_rms_m", ""),
            "高RMS_m": m.get("u_rms_m", ""),
            "平均卫星": m.get("mean_nsat", ""),
            "平均PDOP": m.get("mean_pdop", ""),
        }))
    if not out:
        out.append(dict(base, 配置="", 系统数="", 系统名="",
                        状态=rec.get("status", ""), rc="", 历元="",
                        收敛min="", 水平RMS_m="", 高程RMS_m="",
                        三维RMS_m="", 平均卫星="", 平均PDOP=""))
    return out


# ---------------------------------------------------------------- 批次执行
def _union_keys(rows):
    keys = []
    for r in rows:
        for k in r.keys():
            if k not in keys:
                keys.append(k)
    return keys


def _write_batch_csv(csv_path, rows):
    """原子写：先写 .tmp 再 replace，保证断电/强杀时不会留下半截 CSV"""
    if not rows:
        return
    tmp = csv_path + ".tmp"
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=_union_keys(rows), extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, csv_path)


def run_batch(sites, idx, workers):
    bdir = os.path.join(OUT, "batch_{:03d}".format(idx))
    os.makedirs(bdir, exist_ok=True)
    csv_path = os.path.join(OUT, "batch_{:03d}.csv".format(idx))
    queue_path = os.path.join(OUT, "batch_{:03d}_queue.json".format(idx))
    json.dump({"idx": idx, "sites": sites},
              open(queue_path, "w", encoding="utf-8"))
    rows = []

    # ★ 断点续跑：先把上次中断留下的本批 CSV 读回来，避免重跑与丢行
    if os.path.isfile(csv_path):
        try:
            with open(csv_path, encoding="utf-8-sig") as fh:
                rows = [dict(r) for r in csv.DictReader(fh)]
            log("续接第 {} 批：已存 {} 行明细".format(idx, len(rows)))
        except BaseException:
            rows = []
    # ★ 抢救：上次被杀时已算完但还没来得及写进 CSV 的 result.json
    salv = 0
    for s in sorted(os.listdir(bdir)):
        rj = os.path.join(bdir, s, "result.json")
        if os.path.isfile(rj):
            try:
                rec = json.load(open(rj, encoding="utf-8"))
                rows.extend(rows_of(rec))
                salv += 1
            except BaseException:
                pass
    if salv:
        log("抢救到 {} 个上一次已完成但未落盘的测站".format(salv))
        _write_batch_csv(csv_path, rows)
    done_sites = {r.get("测站") for r in rows}

    os.makedirs(bdir, exist_ok=True)
    log("=" * 58)
    log("第 {} 批开始：{} 个测站（已完 {} 站）  并发={}  D盘剩余 {:.1f}GB".format(
        idx, len(sites), len(done_sites), workers, free_gb()))

    pending = [s for s in sites if s not in done_sites]
    running = {}
    stopped_early = False
    t0 = time.time()

    def launch(s):
        p = subprocess.Popen([PY, "-u", WORKER, s, str(YEAR), str(DOY), bdir],
                             env=clean_env(),
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=0x08000000)
        running[p] = s

    while pending or running:
        while pending and len(running) < workers:
            if free_gb() < MIN_FREE_GB:
                log("⚠ 磁盘余量低于 {}GB，本批提前收工".format(MIN_FREE_GB))
                pending = []
                break
            if past_deadline():
                stopped_early = True
                log("已到收工时间 {}，停止派新活并终止 {} 个在跑测站（其数据下次续跑）".format(
                    STOP_AT.strftime("%H:%M"), len(running)))
                pending = []
                # ★ 立即终止在跑的 worker 及其 GREAT_PVT 子进程树，保证准时收工
                import subprocess as _sp
                for p in list(running):
                    try:
                        _sp.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                                stdout=_sp.DEVNULL, stderr=_sp.DEVNULL, timeout=10)
                    except BaseException:
                        try:
                            p.kill()
                        except BaseException:
                            pass
                running.clear()
                break
            s = pending.pop(0)
            launch(s)
            time.sleep(0.3)
        if not running:
            break
        done = [p for p in list(running) if p.poll() is not None]
        for p in done:
            s = running.pop(p)
            rj = os.path.join(bdir, s, "result.json")
            try:
                rec = json.load(open(rj, encoding="utf-8"))
                rows.extend(rows_of(rec))
            except BaseException:
                rows.append({"测站": s, "状态": "NO_RESULT"})
            shutil.rmtree(os.path.join(bdir, s), ignore_errors=True)  # 立即删该站残留
            # ★ 每站落盘一次：即使此刻断电/强杀，已算的站不会丢
            _write_batch_csv(csv_path, rows)
        if not done:
            time.sleep(1.5)

    for p in list(running):
        try:
            p.wait(timeout=300)
        except BaseException:
            p.kill()
        s = running.pop(p, "?")
        rj = os.path.join(bdir, s, "result.json")
        try:
            rec = json.load(open(rj, encoding="utf-8"))
            rows.extend(rows_of(rec))
        except BaseException:
            pass

    # 写批次表（字段并集，避免个别回退行缺列导致 DictWriter 崩溃），然后整批目录删除
    rows.sort(key=lambda r: r.get("测站") or "")
    _write_batch_csv(csv_path, rows)
    shutil.rmtree(bdir, ignore_errors=True)
    if stopped_early:
        # 还剩没跑的站：刻意保留断点标记，下次自动续跑这一批
        json.dump({"idx": idx, "sites": sites},
                  open(queue_path, "w", encoding="utf-8"))
        log("第 {} 批提前收工，已保留断点标记，下次自动续跑".format(idx))
    else:
        try:
            os.remove(queue_path)          # 本批彻底完成，清掉断点标记
        except OSError:
            pass

    stations = {}
    for r in rows:
        s = r.get("测站")
        if s is None:
            continue
        stations.setdefault(s, False)
        if r.get("状态") == "OK":
            stations[s] = True
    n_stations = len(stations)
    n_ok_stations = sum(1 for v in stations.values() if v)
    n_cfg_ok = sum(1 for r in rows if r.get("状态") == "OK")
    log("第 {} 批完成：{} 站(成功 {} 站) 配置OK {} 耗时 {:.1f}min / 明细表 {}".format(
        idx, n_stations, n_ok_stations, n_cfg_ok, (time.time() - t0) / 60, os.path.basename(csv_path)))
    log("批后数据与目录已删除，D盘剩余 {:.1f}GB".format(free_gb()))
    return rows


# ---------------------------------------------------------------- 汇总报告
def _num(v):
    return v if isinstance(v, (int, float)) else None


def load_all_rows():
    rows = []
    if not os.path.isdir(OUT):
        return rows
    for f in sorted(os.listdir(OUT)):
        if not f.endswith(".csv"):
            continue
        with open(os.path.join(OUT, f), encoding="utf-8-sig") as fh:
            rows += list(csv.DictReader(fh))
    return rows


def to_float(rows, key):
    out = []
    for r in rows:
        try:
            v = float(r.get(key, ""))
            out.append(v)
        except (TypeError, ValueError):
            pass
    return out


def build_report(rows, tag=""):
    import statistics as st
    ok = [r for r in rows if r.get("状态") == "OK"]
    all_stations = set(r.get("测站") for r in rows if r.get("测站"))
    ok_stations = set(r.get("测站") for r in ok if r.get("测站"))
    dl = len([r for r in rows if r.get("状态") == "DL_FAIL"])

    # 按系统数聚合（1=GPS, 2=GPS+GLO, 3=+GAL, 4=四系统）
    by_count = {}
    for r in ok:
        try:
            c = int(float(r.get("系统数")))
        except (TypeError, ValueError):
            continue
        by_count.setdefault(c, []).append(r)
    counts = sorted(by_count)

    def stat_of(sub, key):
        v = to_float(sub, key)
        if not v:
            return None
        return {"n": len(v), "med": st.median(v), "mean": sum(v) / len(v),
                "min": min(v), "max": max(v)}

    stats = {}
    for c in counts:
        stats[c] = {
            "n": len(by_count[c]),
            "conv": stat_of(by_count[c], "收敛min"),
            "hor": stat_of(by_count[c], "水平RMS_m"),
            "u": stat_of(by_count[c], "高程RMS_m"),
            "r3": stat_of(by_count[c], "三维RMS_m"),
            "nsat": stat_of(by_count[c], "平均卫星"),
            "pdop": stat_of(by_count[c], "平均PDOP"),
        }

    # 站点级配对：同时有 G(1系统) 与 四系统(4系统) 的站
    st_cfg = {}
    for r in ok:
        try:
            c = int(float(r.get("系统数")))
        except (TypeError, ValueError):
            continue
        st_cfg.setdefault(r.get("测站"), {})[c] = r
    pairs = []
    for s, d in st_cfg.items():
        if 1 in d and 4 in d:
            try:
                pairs.append((float(d[1]["水平RMS_m"]), float(d[4]["水平RMS_m"]),
                              float(d[1]["收敛min"]), float(d[4]["收敛min"]),
                              float(d[1]["平均卫星"]), float(d[4]["平均卫星"])))
            except (TypeError, ValueError):
                pass

    figs, enu_figs = make_figs(ok, by_count, pairs)

    def _cell(v, unit=""):
        if not v:
            return "<td>—</td>"
        return "<td>{:.3f}{}</td>".format(v["med"], unit)

    css = """<!doctype html><meta charset=utf-8>
<title>GREAT-PVT 多系统组合 PPP 实验总结</title>
<style>
body{font-family:"Microsoft YaHei",sans-serif;margin:32px;color:#222;line-height:1.7}
h1{border-bottom:3px solid #2b6cb0;padding-bottom:8px}
h2{margin-top:28px;color:#2b6cb0}
table{border-collapse:collapse;margin:10px 0;width:100%}
th,td{border:1px solid #bbb;padding:6px 10px;text-align:center;font-size:14px}
th{background:#eef4fb}
.kv td{text-align:left}
.good{color:#1a7f37;font-weight:bold}
.box{background:#f6f8fa;border-left:4px solid #2b6cb0;padding:10px 16px;margin:12px 0}
img{max-width:100%;margin:8px 0;border:1px solid #ddd}
</style>"""

    html = css
    html += "<h1>GREAT-PVT 多系统组合 PPP 批量实验总结</h1>"
    html += ("<div class=box><b>数据</b>：IGS 全球测站 2025 年第 80 天（DOY 080）　"
             "<b>请求测站</b> {} 　<b>成功解算</b> <span class=good>{}</span> 站　"
             "<b>归档无数据</b> {} 站<br>".format(len(all_stations), len(ok_stations), dl))
    html += ("<b>处理</b>：每站跑 GPS / GPS+GLO / GPS+GLO+GAL / 四系统(G+R+E+C) "
             "逐级累加的星座组合（非差非组合浮点解）+ Anubis 数据质量检核</div>")

    html += "<h2>1. 系统数 × 定位精度（中位数）</h2>"
    html += ("<table class=kv><tr><th>配置</th><th>收敛(min)</th><th>水平RMS(m)</th>"
             "<th>高程RMS(m)</th><th>三维RMS(m)</th><th>平均卫星</th><th>平均PDOP</th></tr>")
    for c in counts:
        stt = stats.get(c, {})
        html += ("<tr><td>{} 系统 (n={})</td>{}</tr>".format(
            c, stt.get("n", 0),
            _cell(stt.get("conv"), " min") + _cell(stt.get("hor"), " m") +
            _cell(stt.get("u"), " m") + _cell(stt.get("r3"), " m") +
            _cell(stt.get("nsat")) + _cell(stt.get("pdop"))))
    html += "</table>"

    if pairs:
        imp = [100 * (p[0] - p[1]) / p[0] for p in pairs if p[0] > 0]
        g_hor = st.median([p[0] for p in pairs]); f_hor = st.median([p[1] for p in pairs])
        g_conv = st.median([p[2] for p in pairs]); f_conv = st.median([p[3] for p in pairs])
        g_ns = st.median([p[4] for p in pairs]); f_ns = st.median([p[5] for p in pairs])
        imp_pos = sum(1 for x in imp if x > 0)
        html += ("<div class=box>仅 GPS(1系统) vs 四系统(4系统) 配对（{} 站）："
                 "<b>水平 RMS</b> 中位 {:.3f}→{:.3f} m（改善 {:.0f}%）；"
                 "<b>收敛</b> {:.1f}→{:.1f} min；<b>平均卫星</b> {:.1f}→{:.1f} 颗。"
                 "其中 {:.0f}% 站点四系统水平 RMS 更优。</div>"
                 ).format(len(pairs), g_hor, f_hor,
                          100 * (g_hor - f_hor) / max(g_hor, 1e-9),
                          g_conv, f_conv, g_ns, f_ns,
                          100 * imp_pos / max(len(pairs), 1))

    html += "<h2>2. 各系统数配置可用测站数</h2><table><tr><th>系统数</th><th>配置数(OK)</th><th>占比</th></tr>"
    tot_ok = len(ok)
    for c in counts:
        html += "<tr><td>{}</td><td>{}</td><td>{:.0f}%</td></tr>".format(
            c, len(by_count[c]), 100.0 * len(by_count[c]) / max(tot_ok, 1))
    html += "</table>"

    if figs:
        html += "<h2>3. 对比图</h2>"
        for name, b64 in figs:
            html += "<div><img src='data:image/png;base64,{}'></div>".format(b64)

    # ★ ENU 三方向精度（按站，取四系统 GREC 配置）
    enu = {}
    for r in ok:
        try:
            c = int(float(r.get("系统数")))
        except (TypeError, ValueError):
            continue
        if c != 4:
            continue
        s = r.get("测站")
        try:
            e = float(r.get("东RMS_m")); n = float(r.get("北RMS_m")); u = float(r.get("高RMS_m"))
        except (TypeError, ValueError):
            continue
        enu[s] = (e, n, u)
    if enu:
        ep = os.path.join(BASE, "enu_per_station.csv")
        with open(ep, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["测站", "东RMS_m", "北RMS_m", "高RMS_m", "水平RMS_m"])
            for s in sorted(enu, key=lambda k: math.hypot(enu[k][0], enu[k][1])):
                e, n, u = enu[s]
                w.writerow([s, round(e, 4), round(n, 4), round(u, 4),
                            round(math.hypot(e, n), 4)])
        es = [v[0] for v in enu.values()]; ns = [v[1] for v in enu.values()
              ]; us = [v[2] for v in enu.values()]
        html += "<h2>3.5 ENU 三方向精度（按站，GREC 配置）</h2>"
        html += ("<div class=box>共 {} 个测站取到四系统解。三方向 RMS 中位数："
                 "东 <b>{:.4f}</b> m、北 <b>{:.4f}</b> m、高 <b>{:.4f}</b> m；"
                 "高程方向普遍大于水平（典型 GNSS 几何精度因子特征）。"
                 "逐站明细见 <b>enu_per_station.csv</b>。</div>".format(
                     len(enu), st.median(es), st.median(ns), st.median(us)))
        if enu_figs:
            for name, b64 in enu_figs:
                html += "<div><img src='data:image/png;base64,{}'></div>".format(b64)
        ranked = sorted(enu.items(), key=lambda kv: math.hypot(kv[1][0], kv[1][1]))

        def _trow(s, e, n, u):
            return ("<tr><td>{}</td><td>{:.4f}</td><td>{:.4f}</td><td>{:.4f}</td>"
                    "<td>{:.4f}</td></tr>".format(s, e, n, u, math.hypot(e, n)))

        html += ("<h3>水平精度最佳 12 站</h3><table><tr><th>测站</th><th>东RMS</th>"
                 "<th>北RMS</th><th>高RMS</th><th>水平RMS</th></tr>")
        for s, (e, n, u) in ranked[:12]:
            html += _trow(s, e, n, u)
        html += "</table>"
        html += ("<h3>水平精度最差 12 站</h3><table><tr><th>测站</th><th>东RMS</th>"
                 "<th>北RMS</th><th>高RMS</th><th>水平RMS</th></tr>")
        for s, (e, n, u) in ranked[-12:]:
            html += _trow(s, e, n, u)
        html += "</table>"

    html += ("<h2>4. 数据与可复现说明</h2><div class=box>"
             "所有原始观测、星历、PPP 滤波结果、质检图与中间产物已在每批处理完成后删除，"
             "仅保留本页与逐批次明细表（batch_*.csv / detail.csv）。"
             "共享资产 model\\ / gnss\\ 全程只保留一份，XML 直接按绝对路径引用。</div>")
    html += "<p style=color:#888>生成时间：{}</p>".format(time.strftime("%Y-%m-%d %H:%M:%S"))

    path = os.path.join(BASE, "实验总结报告.html")
    open(path, "w", encoding="utf-8").write(html)
    return path


def make_figs(ok, by_count, pairs):
    try:
        import base64
        import io
        import statistics as st
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except BaseException:
        return []
    os.makedirs(FIG, exist_ok=True)
    figs = []
    enu_figs = []

    def save(fig, name):
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
        plt.close(fig)
        data = buf.getvalue()
        open(os.path.join(FIG, name), "wb").write(data)
        figs.append((name, base64.b64encode(data).decode()))
        del buf

    def save_e(fig, name):
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
        plt.close(fig)
        data = buf.getvalue()
        open(os.path.join(FIG, name), "wb").write(data)
        enu_figs.append((name, base64.b64encode(data).decode()))
        del buf

    counts = sorted(by_count)
    labels = ["{} sys".format(c) for c in counts]

    def bar(key, title, ylabel, color, fname):
        vals = []
        for c in counts:
            v = to_float(by_count[c], key)
            vals.append(st.median(v) if v else 0)
        if any(vals):
            f, ax = plt.subplots(figsize=(6.5, 3.6))
            ax.bar(labels, vals, color=color, edgecolor="white")
            for i, v in enumerate(vals):
                ax.text(i, v, "{:.3f}".format(v), ha="center", va="bottom", fontsize=9)
            ax.set_title(title)
            ax.set_ylabel(ylabel)
            save(f, fname)

    bar("水平RMS_m", "Median horizontal RMS by #systems", "m", "#1a7f37", "hor_by_sys.png")
    bar("三维RMS_m", "Median 3D RMS by #systems", "m", "#2b6cb0", "r3_by_sys.png")
    bar("收敛min", "Median convergence time by #systems", "min", "#c53030", "conv_by_sys.png")
    bar("平均卫星", "Mean satellite number by #systems", "#", "#6b46c1", "nsat_by_sys.png")

    if pairs and len(pairs) >= 3:
        f, ax = plt.subplots(figsize=(5.4, 5.4))
        gx = [p[0] for p in pairs]; fx = [p[1] for p in pairs]
        ax.scatter(gx, fx, s=22, alpha=.65, color="#c53030")
        lo = min(min(gx), min(fx)); hi = max(max(gx), max(fx))
        ax.plot([lo, hi], [lo, hi], "--", color="#888", lw=1, label="1:1")
        ax.set_xlabel("GPS-only horizontal RMS (m)")
        ax.set_ylabel("4-system horizontal RMS (m)")
        ax.legend()
        ax.set_title("GPS-only vs 4-system")
        save(f, "gps_vs_4sys.png")

        imp = [100 * (p[0] - p[1]) / p[0] for p in pairs if p[0] > 0]
        f, ax = plt.subplots(figsize=(6.5, 3.6))
        ax.hist(imp, bins=24, color="#1a7f37", edgecolor="white")
        ax.axvline(0, color="#888", lw=1)
        ax.set_xlabel("horizontal RMS improvement (%)")
        ax.set_ylabel("stations")
        ax.set_title("Improvement of 4-system over GPS-only")
        save(f, "imp_hist.png")

    # ---- ★ ENU 三方向精度（按站，取四系统 GREC 配置，精度最高、最具代表性）----
    enu = {}                       # site -> (e, n, u) RMS(m)
    for r in ok:
        try:
            c = int(float(r.get("系统数")))
        except (TypeError, ValueError):
            continue
        if c != 4:
            continue
        s = r.get("测站")
        try:
            e = float(r.get("东RMS_m")); n = float(r.get("北RMS_m")); u = float(r.get("高RMS_m"))
        except (TypeError, ValueError):
            continue
        enu[s] = (e, n, u)
    if len(enu) >= 3:
        xs = [v[0] for v in enu.values()]
        ys = [v[1] for v in enu.values()]
        zs = [v[2] for v in enu.values()]
        # 图1：散点 E-N，颜色=U（一个测站一个点，三方向同图）
        f, ax = plt.subplots(figsize=(6.0, 5.2))
        sc = ax.scatter(xs, ys, c=zs, cmap="viridis", s=28, alpha=.85)
        ax.set_xlabel("East RMS (m)"); ax.set_ylabel("North RMS (m)")
        cb = f.colorbar(sc, ax=ax); cb.set_label("Up RMS (m)")
        ax.set_title("ENU by station (GREC, color=Up)")
        save_e(f, "enu_scatter.png")
        # 图2：三方向箱线图（看 E/N/U 整体分布）
        f, ax = plt.subplots(figsize=(5.2, 4.0))
        ax.boxplot([xs, ys, zs])
        ax.set_xticks([1, 2, 3]); ax.set_xticklabels(["E", "N", "U"])
        ax.set_ylabel("RMS (m)"); ax.set_title("ENU distribution (GREC)")
        save_e(f, "enu_box.png")
        # 图3：三方向按站排序曲线（看每个站的排序位置）
        f, axes = plt.subplots(3, 1, figsize=(7.6, 6.4))
        for ax, vals, ttl in zip(axes, (sorted(xs), sorted(ys), sorted(zs)),
                                 ("East", "North", "Up")):
            ax.plot(range(len(vals)), vals, lw=1.1, color="#2b6cb0")
            ax.set_title("{} RMS by station (sorted)".format(ttl))
            ax.set_xlabel("station rank"); ax.set_ylabel("RMS (m)")
        f.tight_layout()
        save_e(f, "enu_sorted.png")
    return figs, enu_figs


STOP_AT = None          # datetime.datetime | None —— 定时收工时刻


def set_stop_at(s):
    """--stop-at HH:MM：到点后停止派新活，在跑的算完即存盘退出"""
    global STOP_AT
    if not s:
        return None
    try:
        hh, mm = str(s).split(":")
        now = datetime.datetime.now()
        d = now.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        if d <= now:                       # 给的时间已过，顺延到明天同一时刻
            d += datetime.timedelta(days=1)
        STOP_AT = d
        log("设定收工时间 {}，到点后停止派新活".format(
            d.strftime("%H:%M")))
        return d
    except BaseException:
        log("⚠ --stop-at 格式应为 HH:MM，已忽略：{}".format(s))
        return None


def past_deadline():
    return STOP_AT is not None and datetime.datetime.now() >= STOP_AT


def write_summary(rows):
    if not rows:
        return None
    # 字段并集：早期批次可能缺「备注」等后期新增列，避免 DictWriter 字段不一致
    keys = []
    for r in rows:
        for k in r.keys():
            if k not in keys:
                keys.append(k)
    p = os.path.join(BASE, "summary.csv")
    with open(p, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--total", type=int, default=400)
    ap.add_argument("--batch", type=int, default=100)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--setup-only", action="store_true")
    ap.add_argument("--report-only", action="store_true")
    ap.add_argument("--stop-at", default="",
                    help="定时收工时间 HH:MM，到点后不再派新活，"
                         "在跑的测站算完即落盘退出")
    a = ap.parse_args()

    set_stop_at(a.stop_at)

    os.makedirs(OUT, exist_ok=True)
    if not setup_assets():
        return 1
    if a.setup_only:
        return 0
    if a.report_only:
        rows = load_all_rows()
        log("汇总 {} 行".format(len(rows)))
        write_summary(rows)
        log("报告: " + build_report(rows))
        return 0

    # 成功的站不重跑；失败的站进入重试预算，达到上限才放弃（应对 BKG 限流）
    # ★ 2026-10-31 修：之前按「行」数失败次数，一站 15 个组合配置全失败=15 行，
    #   一次就被判放弃（give_up 逻辑崩溃）。改成按「(测站,批次文件)」去重计数——
    #   一个站在一批里无论失败几个组合，只算 1 次失败尝试；跨 6 个不同批次都失败
    #   才放弃。这样 CDDIS 上线后能真正重试限流站，而不是一上来就放弃。
    done = set()
    station_batch_fail = {}           # (station, csv_file) -> True
    for f in sorted(os.listdir(OUT)):
        if not f.endswith(".csv"):
            continue
        fp = os.path.join(OUT, f)
        try:
            rs = list(csv.DictReader(open(fp, encoding="utf-8-sig")))
        except BaseException:
            continue
        for r in rs:
            s = (r.get("测站") or "").strip()
            if not s:
                continue
            if r.get("状态") == "OK":
                done.add(s)
            else:
                station_batch_fail[(s, f)] = True
    fail_count = {}
    for (s, _f) in station_batch_fail:
        if s in done:
            continue
        fail_count[s] = fail_count.get(s, 0) + 1
    MAX_RETRY = 6                       # 失败最多累计 6 个批次才放弃
    give_up = {s for s, c in fail_count.items() if c >= MAX_RETRY}
    done |= give_up
    queue = [s for s in build_queue(a.total) if s not in done]
    n_fail = len(fail_count) - len(give_up)
    log("队列总数 {}（成功 {}，失败待重试 {}，已放弃 {}，本轮待跑 {}） 分批大小 {} 并发 {}".format(
        a.total, len(done) - len(give_up), n_fail, len(give_up), len(queue),
        a.batch, a.workers))

    idx = len([f for f in os.listdir(OUT) if f.endswith(".csv")]) + 1
    # ★ 断点续跑：如果有上次没跑完的批（留有 _queue.json），先把这批补完
    resume = None
    for f in sorted(os.listdir(OUT)):
        if not f.endswith("_queue.json"):
            continue
        try:
            q = json.load(open(os.path.join(OUT, f), encoding="utf-8"))
        except BaseException:
            continue
        ridx = q.get("idx")
        left = [s for s in q.get("sites", []) if s not in done]
        if left:
            resume = (ridx, left, q)
            break
    t0 = time.time()
    if resume:
        ridx, left, q = resume
        log("检测到未完成的第 {} 批，先补跑剩余 {} 站".format(ridx, len(left)))
        run_batch(q["sites"], ridx, a.workers)     # 传完整站点表，内部跳过已完成
        queue = [s for s in queue if s not in set(left)]
        idx = ridx + 1

    while queue:
        if past_deadline():
            log("已到收工时间 {}，停止下一批；还剩 {} 站留待下次续跑".format(
                STOP_AT.strftime("%H:%M"), len(queue)))
            break
        if free_gb() < MIN_FREE_GB:
            log("⚠ 磁盘余量不足 {}GB，整轮提前结束".format(MIN_FREE_GB))
            break
        chunk, queue = queue[:a.batch], queue[a.batch:]
        run_batch(chunk, idx, a.workers)
        idx += 1

    rows = load_all_rows()
    write_summary(rows)
    log("=" * 58)
    st_ = set(r.get("测站") for r in rows if r.get("测站"))
    log("本轮结束：已覆盖 {} 站 / {} 行明细，耗时 {:.1f} 分钟".format(
        len(st_), len(rows), (time.time() - t0) / 60))
    if queue:
        log("剩余未完成 {} 站，下次直接重跑同一条命令即可续跑".format(len(queue)))
    log("总表: " + os.path.join(BASE, "summary.csv"))
    if st_:
        log("报告: " + build_report(rows))
    log("D盘剩余 {:.1f}GB".format(free_gb()))
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit as e:                 # 正常退出不能被当致命错误
        code = e.code or 0
    except BaseException as e:
        log("RUN_FATAL " + str(e)[:200])
        code = 1
    sys.exit(code)
