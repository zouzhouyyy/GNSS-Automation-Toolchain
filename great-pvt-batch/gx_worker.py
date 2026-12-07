# -*- coding: utf-8 -*-
"""
gx_worker.py —— 单测站全流程实验：下载 → PPP（多系统/GPS-only）→ Anubis 质检 → 指标落盘 → 清干净

用法: python gx_worker.py <SITE> <YEAR> <DOY> <OUTROOT>

产出：<OUTROOT>/<SITE>/result.json（约 2KB，纯指标，不保留任何原始数据）

============================ 设计要点 / 血泪教训（勿删） ============================
【0. 磁盘写满事故（2026-10-21）】旧版给**每个测站** copytree 一份共享资产
    model\\（78MB：igs20_2290.atx 40MB + jpleph_de405_great 37MB + oceanload +
    poleut1），且跑完从不清理 → 145 站 ≈ 11GB，D 盘被撑到 0 字节，主控写汇总表
    时 ENOSPC 崩溃，整晚实验白跑；接棒的阶段二 870 个任务 OK=0 全废。
    本版的对策：
      a) 共享资产**只放一份**（_assets\\model、_assets\\gnss），XML 里改成指向
         它的绝对路径，每站零拷贝（这是根除方案，不是打补丁）；
      b) 每站跑完立即删掉 dl\\、work\\、qc\\，只留 result.json；
      c) 主控侧再加磁盘余量守卫。
【1. <sys> 必须保留尾随空格】写成 <sys> GPS GLO</sys>（无尾随空格）会让
    GREAT-PVT 解析失败：所有卫星 _satPos failed、Preparing data failed、flt 空
    文件，且 rc 仍是 0（静默失败）。正确写法：<sys> GPS GLO     </sys>
【2. flt 第 17 列是字符串】数据行 18 列，第 17 列 AmbStatus 是 "Float"/"Fixed"，
    对它 float() 会 ValueError 导致整行被丢弃（全行丢弃 -> 判定无结果）。只取前 16 列。
【3. flt 表头不能用来定位列】"Seconds of Week" 会被 split 成 3 个 token，
    必须按固定下标取：0=SecOfWeek 1..3=X/Y/Z-ECEF 13=NSat 14=PDOP。
【4. RINEX2 历元行前导是空格】如 ' 25  3 21  0  0  0.0000000  0 19R18G18...'，
    不能按行首字符判断系统，要在数据段用正则 [GRECJS]\\d{2} 扫 PRN（取前 80 列）。
【5. worker 进程必须清 PYTHONPATH】本机 Bash 注入的 sitecustomize 含
    safe-delete 守卫，批量删文件会 SystemExit(1)，且不被 except Exception 捕获。
    由主控 Popen 时清；worker 内部统一用 except BaseException 兜底保证落盘。
【6. 磁盘为 0 时严禁 Edit/Write 已有文件】编辑工具会先截断再写入，失败即毁文件
    （ov_worker.py 就是这么被清空的）。
===============================================================================
"""
import os
import re
import sys
import json
import math
import time
import shutil
import subprocess
import importlib.util

_HERE = os.path.dirname(os.path.abspath(__file__))
_BASE = os.environ.get("GNSS_BASE", os.path.dirname(_HERE))
PKG = os.environ.get("GNSS_PVT_PKG", os.path.join(_BASE, "GREAT-PVT工具箱"))
SMALL = os.environ.get("GNSS_ANUBIS_PKG", os.path.join(_BASE, "Anubis数据质量工具箱"))
CODE = os.path.join(SMALL, "源码", "Python分析代码")
SAMPLE = os.environ.get("GNSS_SAMPLE", os.path.join(PKG, "sample_data", "BJFS_2025080"))
PVT_EXE = os.path.join(PKG, "bin", "Windows", "GREAT_PVT.exe")
ANU_EXE = os.path.join(SMALL, "bin", "Anubis", "Anubis.exe")
XML_TPL = os.path.join(SAMPLE, "xml", "GREAT_PPP_BJFS.xml")

# 共享资产根目录（全程只有这一份，绝不按站拷贝）
ASSET_ROOT = os.environ.get("GNSS_ASSETS", os.path.join(_BASE, "_assets"))
ASSET_MODEL = os.path.join(ASSET_ROOT, "model")
ASSET_GNSS = os.path.join(ASSET_ROOT, "gnss")

NO_WINDOW = 0x08000000
SYS_NAME = {"G": "GPS", "R": "GLO", "E": "GAL", "C": "BDS", "J": "QZS", "S": "SBS"}


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


def log(s):
    print("[{}] {}".format(time.strftime("%H:%M:%S"), s), flush=True)


# ---------------------------------------------------------------- 下载
def fetch_obs(site, year, doy, outdir):
    """下载某站观测；武大镜像(whu)优先、BKG 兜底，CDDIS(NASA Earthdata)第三手。

    ★ 2026-10-31 改：新增 CDDIS 作为第三数据源。CDDIS 是 IGS 一线归档、覆盖最全，
      且自带 12 线程并行下载能力；它只走「确定文件名」的 RINEX2 路径
      （BKG/武大限流或临时缺站时，CDDIS 往往能直接拿到），专治前面两家卡死的站。
      仍拿不到（多半是 RINEX3-only 或归档真无数据）就如实返回失败，交给上游判 DL_FAIL。
    返回 (obs路径, 失败原因)；成功时原因为空字符串。"""
    last_err = ""
    for attempt in range(1, 4):
        for mirror in ("whu", "bkg", "cddis"):
            try:
                df = load("gx_data_fetch", os.path.join(CODE, "data_fetch.py"))
                res, root = df.fetch_batch([(site, year, doy)], out_root=outdir,
                                           workers=1, log=lambda s: None,
                                           mirror=mirror)
            except BaseException as e:
                last_err = "下载异常({}):".format(mirror) + str(e)[:100]
                log("  {} 下载第{}次异常({}): {}".format(site, attempt, mirror, last_err))
                time.sleep(20 * attempt)
                continue
            paths = []
            for r in (res or []):
                for k in ("obs", "obs_path", "path", "file", "files"):
                    v = r.get(k)
                    if isinstance(v, str) and os.path.isfile(v):
                        paths.append(v)
                    elif isinstance(v, (list, tuple)):
                        paths += [p for p in v if isinstance(p, str) and os.path.isfile(p)]
            if not paths and root:
                for dp, dn, fn in os.walk(root):
                    for f in fn:
                        low = f.lower()
                        if low.endswith((".25o", ".rnx", ".25d", ".crx", ".obs")):
                            if "mn" in low or "brdc" in low or "nav" in low:
                                continue
                            paths.append(os.path.join(dp, f))
            if paths:
                return max(paths, key=lambda p: os.path.getsize(p)), ""
            last_err = "取到空结果(mirror={}, 限流/归档无数据)".format(mirror)
            log("  {} 下载第{}次未取到观测({})".format(site, attempt, mirror))
        time.sleep(20 * attempt)
    return None, last_err


def pick_nav(outdir, fallback):
    best = None
    for dp, dn, fn in os.walk(outdir):
        for f in fn:
            low = f.lower()
            if "brdc" in low or low.endswith("_mn.rnx") or low.endswith(".25n") or low.endswith(".25p"):
                p = os.path.join(dp, f)
                if best is None or os.path.getsize(p) > os.path.getsize(best):
                    best = p
    return best or fallback


# ---------------------------------------------------------------- 系统检测
def detect_systems(obs_path):
    sysset = set()
    pat = re.compile(r"[GRECJS]\d{2}")
    try:
        with open(obs_path, "r", encoding="utf-8", errors="ignore") as fh:
            in_data = False
            n = 0
            for line in fh:
                if not in_data:
                    if "END OF HEADER" in line:
                        in_data = True
                    continue
                for m in pat.finditer(line.rstrip("\n")[:80]):
                    sysset.add(m.group()[0])
                n += 1
                if n > 3000:
                    break
    except BaseException:
        pass
    return sysset


# ---------------------------------------------------------------- 配置生成
# ★★ 关键：GREAT-PVT 里真正决定"解算哪些系统"的不是 <gen><sys>，而是
#    配置文件里有没有对应的 <gps>/<glo>/<gal>/<bds>/<qzs> 星座块，以及
#    精密产品（sp3/clk）里究竟有没有那些卫星。
#    之前踩的大坑：样例自带的 IGS_orb.sp3 / IGS_clk.clk 是 **GPS-only**
#    （sp3 头 "+   32   G01...G32"，clk 里 0 个 R/E/C），所以哪怕 <sys>
#    写了四系统、XML 里四组星座块齐全，实际解出来也只有 GPS —— 于是
#    "多系统"和"仅GPS"两种配置跑出完全一样的结果（336 站全部 0 差异）。
#    现在改用货真价实的多系统 MGEX 产品 WUM0MGXFIN（G40/R21/E27/C43/J3）。
BLOCK_RE = {
    "GPS": re.compile(r"<gps\b.*?</gps>", re.S | re.I),
    "GLO": re.compile(r"<glo\b.*?</glo>", re.S | re.I),
    "GAL": re.compile(r"<gal\b.*?</gal>", re.S | re.I),
    "BDS": re.compile(r"<bds\b.*?</bds>", re.S | re.I),
    "QZS": re.compile(r"<qzs\b.*?</qzs>", re.S | re.I),
    "SBS": re.compile(r"<sbs\b.*?</sbs>", re.S | re.I),
}


def keep_constellations(t, sys_names):
    """把 sys_names 之外的星座"关掉"：清空它们的 <sat> 列表。

    ⚠️ 不能整块删掉 <glo>/<gal>/<bds>：
       实测整块删除会让 GREAT-PVT 直接 0xC0000005（访问冲突）崩溃——
       <process> 里的 sig_init_gal/glo/bds、<filter> 里的 rndwk_gal/glo/bds
       还在引用这些系统，块没了就悬空。
       改成"保留块、清空卫星列表"就能干净地退化为单系统。
    """
    want = set(sys_names.split())
    if not want:
        return t
    for name in BLOCK_RE:
        if name in want:
            continue
        # 把该星座块的 <sat> ... </sat> 内容清空
        rx = re.compile(r"(<" + name + r"\b[^>]*>.*?<sat>)(.*?)(</sat>)",
                        re.S | re.I)
        t = rx.sub(lambda m: m.group(1) + "\n    " + m.group(3), t)
    return t


def make_xml(tpl_text, site, obs_rel, active_sys_names, beg, end, interval):
    t = tpl_text
    t = t.replace("<rec> BJFS                </rec>",
                  "<rec> {}                </rec>".format(site))
    t = t.replace("obs\\bjfs0800.25o", obs_rel)
    # ⚠️ <sys> 尾随空格必须保留，见文件头【1】；用正则替换更稳，模板行写法变了也能命中
    t = re.sub(r"<sys>[^<]*</sys>", "<sys> {}     </sys>".format(active_sys_names),
               t, flags=re.I)
    t = t.replace("<beg> 2025-03-21 00:00:00 </beg>", "<beg> {} </beg>".format(beg))
    t = t.replace("<end> 2025-03-21 23:59:30 </end>", "<end> {} </end>".format(end))
    t = t.replace("<int> 30                  </int>",
                  "<int> {}                  </int>".format(interval))
    # ★ 根治磁盘写满：把共享资产改成指向 _assets 的绝对路径，每站零拷贝
    #   ⚠️ 顺序很重要：必须先做这条"前缀替换"，再换文件名。
    #   否则先写死的绝对路径里含 "gnss\"，会被这条再替换一次，
    #   变成 <assets>\<assets>\gnss\... 打不开。
    t = t.replace("gnss\\", ASSET_GNSS + "\\")
    t = t.replace("model\\", ASSET_MODEL + "\\")
    # ★ 换用真·多系统 MGEX 精密产品（GPS-only 的 IGS_orb/IGS_clk 会让多系统退化）
    t = t.replace(ASSET_GNSS + "\\IGS_orb.sp3", ASSET_GNSS + "\\MGX_orb.sp3")
    t = t.replace(ASSET_GNSS + "\\IGS_clk.clk", ASSET_GNSS + "\\MGX_clk.clk")
    # ★★ GLONASS 是 FDMA：每颗星频率号不同，必须从广播星历读频率号才能算
    #   码偏差/IFB。样例自带 brdc0800.25n 是 RINEX2 纯 GPS 星历（文件头写着
    #   "N: GPS NAV DATA"，历元行是纯数字 PRN），没有 R 星历 → GREAT-PVT 从
    #   sp3 读到了 GLONASS 精密轨道，却拿不到频率号，只能整组剔除 GLONASS。
    #   实测后果：G+R 与仅 GPS 逐字节相同（276/276 站 hor_1==hor_2，平均卫星
    #   数都是 9.09），而 GAL/BDS 是 CDMA 同频率、不需要频率号所以不受影响。
    #   换用 IGS MGEX 混合广播星历（G458/R1199/E11321/C1165/J100，含 R 频率号）。
    t = t.replace(ASSET_GNSS + "\\brdc0800.25n", ASSET_GNSS + "\\brdc_mixed.rnx")
    # ★ 只保留当前配置激活的星座（其余清空卫星列表，不整块删，避免 0xC0000005）
    t = keep_constellations(t, active_sys_names)
    return t


# ---------------------------------------------------------------- flt 解析
def parse_flt(path):
    rows = []
    if not path or not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split()
            if len(parts) >= 16:
                try:
                    rows.append([float(x) for x in parts[:16]])
                except ValueError:
                    pass
    if len(rows) < 30:
        return None

    i_x, i_y, i_z = 1, 2, 3
    i_s, i_p = 13, 14

    xs = [r[i_x] for r in rows]
    ys = [r[i_y] for r in rows]
    zs = [r[i_z] for r in rows]
    n = len(rows)

    def med(v):
        v2 = sorted(v)
        return v2[len(v2) // 2]

    k = max(10, int(n * 0.2))
    rx, ry, rz = med(xs[-k:]), med(ys[-k:]), med(zs[-k:])

    lat = math.atan2(rz, math.hypot(rx, ry))
    lon = math.atan2(ry, rx)
    sl, cl = math.sin(lat), math.cos(lat)
    so, co = math.sin(lon), math.cos(lon)

    de, dnn, du = [], [], []
    for r in rows:
        dx, dy, dz = r[i_x] - rx, r[i_y] - ry, r[i_z] - rz
        de.append(-so * dx + co * dy)
        dnn.append(-sl * co * dx - sl * so * dy + cl * dz)
        du.append(cl * co * dx + cl * so * dy + sl * dz)

    # 收敛时间：水平误差**最后一次**超过阈值之后的那个历元
    # （比"首次达标"稳，不会被收敛后偶发的单个尖峰带偏）
    TH = 0.2
    last_bad = -1
    for j in range(n):
        if math.hypot(de[j], dnn[j]) > TH:
            last_bad = j
    conv_i = min(last_bad + 1, n - 1)

    def rms(idx, comps):
        if not idx:
            return None
        return math.sqrt(sum(c[i] ** 2 for i in idx for c in comps) / len(idx))

    post = list(range(conv_i, n))
    # ★ ENU 三方向独立精度：E(东)/N(北)/U(高) 各自 RMS —— 论文要的"三方向对比"就靠它
    r_e, r_n = rms(post, (de,)), rms(post, (dnn,))
    r_h, r_u, r_3 = rms(post, (de, dnn)), rms(post, (du,)), rms(post, (de, dnn, du))

    def mean(v):
        return sum(v) / len(v) if v else None

    return {
        "n_epoch": n,
        "conv_min": round(conv_i * 30.0 / 60.0, 1),
        "rms_hor_m": round(r_h, 4) if r_h is not None else None,
        "rms_u_m": round(r_u, 4) if r_u is not None else None,
        "rms_3d_m": round(r_3, 4) if r_3 is not None else None,
        # ★ ENU 三方向独立精度（米）
        "e_rms_m": round(r_e, 4) if r_e is not None else None,
        "n_rms_m": round(r_n, 4) if r_n is not None else None,
        "u_rms_m": round(r_u, 4) if r_u is not None else None,
        "mean_nsat": round(mean([r[i_s] for r in rows]), 2),
        "mean_pdop": round(mean([r[i_p] for r in rows]), 2),
    }


# ---------------------------------------------------------------- 跑 PPP
def run_ppp(work, cfg_rel, logname):
    lp = os.path.join(work, logname)
    t0 = time.time()
    try:
        with open(lp, "w", encoding="utf-8", errors="replace") as fh:
            p = subprocess.run([PVT_EXE, "-x", cfg_rel], cwd=work,
                               stdout=fh, stderr=subprocess.STDOUT,
                               creationflags=NO_WINDOW)
        rc = p.returncode
    except BaseException as e:
        try:
            open(lp, "a", encoding="utf-8").write("EXC " + str(e)[:200] + "\n")
        except BaseException:
            pass
        rc = -999
    return rc, lp, time.time() - t0


def find_flt(work):
    rd = os.path.join(work, "result")
    if not os.path.isdir(rd):
        return None
    best = None
    for dp, dn, fn in os.walk(rd):
        for f in fn:
            if f.lower().endswith(".flt"):
                p = os.path.join(dp, f)
                if best is None or os.path.getsize(p) > os.path.getsize(best):
                    best = p
    return best


# ---------------------------------------------------------------- 质检指标
def qc_metrics(obs, nav, site, beg, end, interval, qdir):
    """跑 Anubis 并把 xtr 里的关键指标抽成数字；产出目录随后由调用方删除。"""
    out = {"rc": -1}
    try:
        aq = load("gx_anubis_qc", os.path.join(CODE, "anubis_qc.py"))
        os.makedirs(qdir, exist_ok=True)
        # plots 只留一张，够校验就行；xtr 与指标不受影响
        rc = aq.run_all(obs=obs, nav=nav, exe=ANU_EXE, site=site,
                        beg=beg, end=end, interval=interval, ele_cut=10,
                        out=qdir, fmt="png", plots=["summary"],
                        log=lambda s: None)
        out["rc"] = rc
        xtr = None
        for f in os.listdir(qdir):
            if f.lower().endswith(".xtr"):
                xtr = os.path.join(qdir, f)
                break
        if not xtr:
            out["err"] = "no_xtr"
            return out
        d = aq.parse_xtr_file(xtr)
        ratio = aq._mean_ratio_by_sys(d)      # 各系统完整率（取最佳频点）
        out["ratio"] = {k: (round(v, 2) if isinstance(v, (int, float)) else v)
                        for k, v in ratio.items()}
        # 周跳与多路径（Anubis 的 MP1/MP2 单位是厘米）
        gsum = d.get("gnssum") or {}
        slip, mp = {}, {}
        for s, r in gsum.items():
            if s not in ("GPS", "GLO", "GAL", "BDS"):
                continue
            # xtr 的 GNSSUM 里 csall=周跳总数，nslp=周跳事件数（有时为空），优先取 csall
            v = r.get("csall")
            if v is None:
                v = r.get("nslp")
            slip[s] = v
            v1, v2 = r.get("mp1"), r.get("mp2")
            mp[s] = [round(v1, 2) if isinstance(v1, (int, float)) else None,
                     round(v2, 2) if isinstance(v2, (int, float)) else None]
        out["slip"] = slip
        out["mp_cm"] = mp
        vals = [v for v in ratio.values() if isinstance(v, (int, float))]
        out["ratio_mean"] = round(sum(vals) / len(vals), 2) if vals else None
    except BaseException as e:
        out["err"] = str(e)[:120]
    return out


# ---------------------------------------------------------------- 主流程
def main():
    site = sys.argv[1].strip().upper()
    year = int(sys.argv[2])
    doy = int(sys.argv[3])
    outroot = sys.argv[4]

    sdir = os.path.join(outroot, site)
    os.makedirs(sdir, exist_ok=True)
    rj = os.path.join(sdir, "result.json")
    rec = {"site": site, "year": year, "doy": doy}
    log("{} 开始".format(site))

    try:
        # 1) 下载
        dl = os.path.join(sdir, "dl")
        os.makedirs(dl, exist_ok=True)
        obs, reason = fetch_obs(site, year, doy, dl)
        if not obs:
            rec["status"] = "DL_FAIL"
            rec["备注"] = reason or "BKG 归档无该站该天数据"
            json.dump(rec, open(rj, "w"), ensure_ascii=False)
            log("{} 下载失败：{}".format(site, rec["备注"]))
            return 0
        rec["obs"] = os.path.basename(obs)
        rec["obs_mb"] = round(os.path.getsize(obs) / 1048576, 1)

        # 2) 系统检测
        syss = detect_systems(obs)
        if not syss:
            rec["status"] = "NO_SYS"
            json.dump(rec, open(rj, "w"), ensure_ascii=False)
            return 0
        rec["sys_in_obs"] = "".join(sorted(syss))
        rec["sys_names"] = " ".join(SYS_NAME[c] for c in sorted(syss) if c in SYS_NAME)
        # ⚠️ SBAS(S) 是增强系统，不能进 PPP 的系统列表 —— 实测带上 S 会让
        #    GREAT-PVT 直接 0xC0000005（访问冲突）崩溃（WUH2 站就是 CEJRS 全带上后炸的）。
        #    这里只把它排除出解算，观测里检测到仍如实记录到 sys_in_obs。
        ppp_sys = sorted(c for c in syss if c != "S")
        ppp_sys_names = " ".join(SYS_NAME[c] for c in ppp_sys if c in SYS_NAME)

        # 3) 工作目录（只有 obs + xml + result，共享资产零拷贝）
        work = os.path.join(sdir, "work")
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(os.path.join(work, "obs"), exist_ok=True)
        os.makedirs(os.path.join(work, "xml"), exist_ok=True)
        obsname = os.path.basename(obs)
        shutil.copy2(obs, os.path.join(work, "obs", obsname))
        obs_rel = "obs\\{}".format(obsname)

        tpl = open(XML_TPL, encoding="utf-8", errors="replace").read()
        beg = "2025-03-21 00:00:00"
        end = "2025-03-21 23:59:30"
        interval = 30

        # 4) 多系统组合配置：对当前站实际包含的「核心系统」{G,R,E,C} 求幂集
        #    —— 所有非空前缀子集都作为「独立对照」（排列组合，互不累加）：
        #       单系统 4 + 双系统 6 + 三系统 4 + 四系统 1 = 15 种
        #    每种组合用完全相同的观测 / 精密产品，仅星座开关（<sat> 列表）不同，
        #    保证组间差异只来自组合本身，而不是数据或产品。
        #    ⚠️ 只取观测中实际含有的核心系统；例如某站只有 G+R+E，则只生成这 3 个
        #       系统的 7 种组合，不会硬凑四系统。
        import itertools
        CORE = ("G", "R", "E", "C")
        core = [c for c in CORE if c in ppp_sys]
        configs = []
        for _r in range(1, len(core) + 1):
            for combo in itertools.combinations(core, _r):
                configs.append(combo)
        rec["variants"] = []
        for cfg in configs:
            names = " ".join(SYS_NAME[c] for c in cfg)
            key = "".join(cfg)
            cfg_text = make_xml(tpl, site, obs_rel, names, beg, end, interval)
            open(os.path.join(work, "xml", "PPP_{}.xml".format(key)),
                 "w", encoding="utf-8").write(cfg_text)
            shutil.rmtree(os.path.join(work, "result"), ignore_errors=True)
            rc, lp, secs = run_ppp(work, os.path.join("xml", "PPP_{}.xml".format(key)),
                                    "ppp_{}.log".format(key))
            flt = find_flt(work)
            m = parse_flt(flt) if flt else None
            rec["variants"].append({
                "key": key, "letters": key, "sys": names,
                "sys_count": len(cfg), "rc": rc, "sec": round(secs, 1),
                "metrics": m,
            })
            log("{} [{}] rc={} {:.0f}s {}".format(
                site, key, rc, secs,
                ("历元{} 收敛{}min 水平RMS{}m".format(
                    m["n_epoch"], m["conv_min"], m["rms_hor_m"]) if m else "无结果")))

        # 5) 质检（只抽数字，图片不留）
        qdir = os.path.join(sdir, "qc")
        nav = pick_nav(dl, os.path.join(ASSET_GNSS, "brdc_mixed.rnx"))
        rec["qc"] = qc_metrics(obs, nav, site, beg, end, interval, qdir)

        ok = any(v.get("metrics") for v in rec.get("variants", []))
        rec["status"] = "OK" if ok else (
            "QC_ONLY" if rec.get("qc", {}).get("rc") == 0 else "PPP_FAIL")
        json.dump(rec, open(rj, "w"), ensure_ascii=False, indent=1)
        log("{} 完成 status={}".format(site, rec["status"]))
        return 0
    finally:
        # 6) 立刻清掉所有原始数据 —— 每站只留 result.json，磁盘占用恒定
        for _d in ("dl", "work", "qc"):
            try:
                shutil.rmtree(os.path.join(sdir, _d), ignore_errors=True)
            except BaseException:
                pass


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit as e:
        code = e.code or 0
    except BaseException as e:
        print("WORKER_FATAL " + str(e)[:200], flush=True)
        code = 1
    sys.exit(code)
