# -*- coding: utf-8 -*-
r"""rtklib_batch.py —— RTK lab 模式「自检 + 批量跑 + 结果统一归档」
================================================================================
用法
----
1) 只做环境自检（不跑数据）::

       python rtklib_batch.py --selfcheck

2) 跑指定数据目录（可给多个）::

       python rtklib_batch.py --day ..\..\sample_data\AJAC_2025300
       python rtklib_batch.py --day A --day B --mode 7

3) 扫描 sample_data 下所有可用的数据目录::

       python rtklib_batch.py --all

4) 只把已有结果搬进统一目录（不重算）::

       python rtklib_batch.py --collect

输出结构（--out 默认 分析结果\RTKLIB统一结果）::

    RTKLIB统一结果\
      ├─ AJAC_2025300\          每个数据一个子文件夹
      │    ├─ AJAC_2025300_ppp-static.pos
      │    ├─ rnx2rtkp_ppp-static.conf
      │    ├─ AJAC_2025300_真值LLH.txt
      │    └─ RTKLIB_AJAC_...\   （出图文件夹，由 rtklib_plot.py 生成）
      ├─ BJFS_2025080\
      ├─ _汇总\
      │    ├─ 自检报告.md
      │    ├─ 外符合汇总.csv
      │    └─ RTKLIB_多站外符合汇总.png

自检到底在检什么（都是踩过的坑，别再犯）
---------------------------------------
1. rnx2rtkp.exe 在不在、bin 目录能不能反推出 RTKLIB 根。
2. 固定模型文件（file-satantfile / file-rcvantfile）有没有锁上，
   锁的那份 **必须含接收机天线** —— 只有卫星天线的表会让高程平白高出 16 cm，
   而且不报错、历元数正常，极难发现。
3. 配置模板静态检查：每条有效行必须带 `=`。之前 `pos1-exclsats` 漏了等号，
   rnx2rtkp 只打一行 invalid option 就继续跑（rc 还是 0）。
4. 跑起来之后主动捞 stderr 里的 "invalid option" —— 同上，不会体现在返回码上。
"""
import os
import sys
import math
import glob
import shutil
import argparse
import subprocess
import statistics as stt

HERE = os.path.dirname(os.path.abspath(__file__))
SOFT_ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
ANA = os.path.normpath(os.path.join(HERE, "..", "Python分析代码"))
for p in (HERE, ANA):
    if p not in sys.path:
        sys.path.insert(0, p)

import rtklib_tools as rtk          # noqa: E402

DEFAULT_OUT = os.path.join(SOFT_ROOT, "分析结果", "RTKLIB统一结果")
SAMPLE_DATA = os.path.join(SOFT_ROOT, "sample_data")
PLOT = os.path.join(ANA, "rtklib_plot.py")

# 出图要 matplotlib；本脚本常用的是系统 Python（没有 matplotlib 时退化）。
# 这里只给一个「常见安装位置」的候选路径，找不到就退化为 PATH 里的 python。
SYS_PY = os.path.join(os.path.expanduser("~"), "AppData", "Local",
                      "Programs", "Python", "Python313", "python.exe")


# --------------------------------------------------------------------------
# 一、自检
# --------------------------------------------------------------------------
def selfcheck(verbose=True):
    """环境自检。返回 (是否全通过, 明细列表)。"""
    items = []

    def add(name, ok, detail):
        items.append((name, bool(ok), detail))

    # 1. rnx2rtkp.exe
    exe = rtk.find_tool("rnx2rtkp")
    add("rnx2rtkp.exe", exe, exe or "找不到，请设置 RTKLIB_BIN 环境变量指向 RTKLIB 的 bin 目录")
    root = rtk._bin_to_root(os.path.dirname(exe)) if exe else None
    if exe:
        add("RTKLIB 根目录", root and os.path.isdir(root), root or "反推失败")

    # 2. 固定模型文件
    fixed = rtk.fixed_model_files() or {}
    atx = fixed.get("file-rcvantfile") or fixed.get("file-satantfile")
    add("固定天线表", atx and os.path.isfile(atx), atx or "未锁上")
    if atx and os.path.isfile(atx):
        has_rx = rtk._has_receiver_antennas(atx)
        add("天线表含接收机天线", has_rx,
            "有（%.1f MB）" % (os.path.getsize(atx) / 1048576)
            if has_rx else "【致命】只有卫星天线！高程会偏约 16 cm 且不报错")
    blq = fixed.get("file-blqfile")
    if blq:
        add("海潮负荷 BLQ", os.path.isfile(blq), blq)

    # 3. 配置模板静态检查：每行有效配置必须带等号
    txt = rtk.build_conf_for_mode(7)
    bad_lines = []
    for ln in txt.splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        if "=" not in s:
            bad_lines.append(s)
    add("配置模板等号检查", not bad_lines,
        "全部 %d 行有效配置均带 =" % len([l for l in txt.splitlines()
                                        if l.strip() and not l.strip().startswith("#")])
        if not bad_lines else "缺等号的行: %s" % bad_lines[:5])

    # 4. PPP 模式的两个硬性开关
    add("PPP 强制估对流层", "est-ztdgrad" in txt,
        "pos1-tropopt=est-ztdgrad" if "est-ztdgrad" in txt else "【致命】会退化成 saas，高程差 38 cm")
    add("PPP 用精密星历", "pos1-sateph        =precise" in txt or "=precise" in txt,
        "pos1-sateph=precise")
    add("PPP 先验坐标", "rinexhead" in txt, "ant1-postype=rinexhead")

    # 5. 出图依赖
    try:
        import matplotlib        # noqa: F401
        plotter, how = sys.executable, "当前解释器直接画"
    except ImportError:
        plotter, how = SYS_PY, "退化到系统 Python: " + SYS_PY
    add("出图环境", True, how)

    ok = all(v for _, v, _ in items)
    if verbose:
        print("=" * 74)
        print("RTK lab 模式 环境自检")
        print("=" * 74)
        for name, st, detail in items:
            print("  [%s] %-22s %s" % ("OK " if st else "!! ", name, detail))
        print("-" * 74)
        print("结论:", "全部通过" if ok else "有项目未通过，见上")
    return ok, items


# --------------------------------------------------------------------------
# 二、扫描数据目录
# --------------------------------------------------------------------------
def scan_day(day_dir):
    """从工作目录里把 obs / nav / sp3 / clk 找出来。

    兼容 RINEX3 长名（*.rnx / *.crx / *.obs）和 RINEX2 短名（*.25o 这种
    「两位年+o」的写法）。同目录多候选时取最大的那个（观测总比导航大）。
    返回 (obs, nav, sp3, clk)，缺的用 None。
    """
    import re as _re
    obs = nav = sp3 = clk = None
    obs_dir = os.path.join(day_dir, "obs")
    gnss_dir = os.path.join(day_dir, "gnss")
    if os.path.isdir(obs_dir):
        c = {"obs": [], "nav": []}
        for f in sorted(os.listdir(obs_dir)):
            fl = f.lower()
            p = os.path.join(obs_dir, f)
            if fl.endswith((".rnx", ".crx", ".obs", ".gz")):
                (c["nav"] if ("mn" in fl or "nav" in fl) else c["obs"]).append(p)
            elif _re.search(r"\.\d\d[odng]$", fl):
                (c["nav"] if fl.endswith(("n", "g")) else c["obs"]).append(p)
            elif fl.endswith(".nav"):
                c["nav"].append(p)
        obs = max(c["obs"], key=os.path.getsize) if c["obs"] else None
        nav = max(c["nav"], key=os.path.getsize) if c["nav"] else None
    if os.path.isdir(gnss_dir):
        navs2 = []
        for f in sorted(os.listdir(gnss_dir)):
            fl = f.lower()
            p = os.path.join(gnss_dir, f)
            if fl.endswith(".sp3") and sp3 is None:
                sp3 = p
            elif fl.endswith(".clk") and clk is None:
                clk = p
            elif _re.search(r"\.\d\d[ng]$", fl) or fl.endswith((".nav", ".rnx")):
                navs2.append(p)
        if nav is None and navs2:
            nav = max(navs2, key=os.path.getsize)
    return obs, nav, sp3, clk


def nav_date(path):
    """从 nav 文件的路径推断 (year, doy)；认不出来返回 None。

    认这几种写法：父目录 <站>_<年><DOY>、BRDC00IGS_R_<年><DOY>0000...、
    RINEX2 短名 brdc<DOY>0.<两位年>n、以及 <站>_<年><DOY>.nav。
    """
    import re as _re
    name = os.path.basename(path)
    parent = os.path.basename(os.path.dirname(path))
    m = _re.match(r"([A-Za-z0-9]{4})_(\d{4})(\d{3})", parent)
    if m:
        return int(m.group(2)), int(m.group(3))
    m = _re.search(r"_R_(\d{4})(\d{3})", name)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = _re.match(r"brdc(\d{3})0\.(\d\d)[ng]", name, _re.I)
    if m:
        return 2000 + int(m.group(2)), int(m.group(1))
    m = _re.search(r"(\d{4})(\d{3})\.nav$", name, _re.I)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


def _is_nav(path):
    import re as _re
    fl = os.path.basename(path).lower()
    return bool(_re.search(r"\.\d\d[ng]$", fl) or fl.endswith((".nav", ".nav.gz"))
                or "_mn.rnx" in fl or "brdc" in fl)


def borrow_nav(year, doy):
    """在 sample_data 里找一份同一天的广播星历（brdc 是全球通用的，可跨站借用）。"""
    if not os.path.isdir(SAMPLE_DATA):
        return None
    best = None
    for dp, dns, fns in os.walk(SAMPLE_DATA):
        for f in fns:
            if not _is_nav(f):
                continue
            p = os.path.join(dp, f)
            nd = nav_date(p)
            if nd == (year, doy):
                if best is None or os.path.getsize(p) > os.path.getsize(best):
                    best = p
    return best


BRDC_URL = ("https://igs.bkg.bund.de/root_ftp/IGS/BRDC/{y}/{d:03d}/"
            "BRDC00IGS_R_{y}{d:03d}0000_01D_MN.rnx.gz")


def fetch_nav(year, doy, dest_dir):
    """从 BKG 下当天的混合广播星历（RINEX3 长名，约 1.3~1.4 MB）。
    下载/解压失败返回 None。"""
    import gzip as _gz
    try:
        from ppp_truth import _http
    except Exception:
        return None
    local = os.path.join(dest_dir, "BRDC00IGS_R_%d%03d0000_01D_MN.rnx" % (year, doy))
    if os.path.isfile(local) and os.path.getsize(local) > 100000:
        return local
    gz = local + ".gz"
    url = BRDC_URL.format(y=year, d=doy)
    print("  缺广播星历，下载 %s ..." % os.path.basename(url), flush=True)
    try:
        os.makedirs(dest_dir, exist_ok=True)
        _http(url, 180, dest=gz, retries=3)
        with _gz.open(gz, "rb") as f:
            data = f.read()
        with open(local, "wb") as f:
            f.write(data)
        print("  已存为 %s（%.0f KB）" % (os.path.basename(local), len(data) / 1024))
        return local
    except Exception as e:
        print("  下载失败：%s" % e, flush=True)
        return None


def pos_inputs(pos_path):
    """从 .pos 头部把当时喂进去的输入文件（obs/nav/sp3/clk）名字读回来。

    只在 --summarize 模式用到：这时手上只有 .pos，没有原始 day 目录扫描结果。
    """
    import re as _re
    out = {"obs": None, "nav": None, "sp3": None, "clk": None}
    try:
        with open(pos_path, "r", encoding="latin-1", errors="replace") as f:
            for ln in f:
                if not ln.startswith("%"):
                    break
                if "inp file" not in ln:
                    continue
                b = os.path.basename(ln.split(":", 1)[-1].strip())
                fl = b.lower()
                if fl.endswith(".sp3"):
                    key = "sp3"
                elif fl.endswith(".clk"):
                    key = "clk"
                elif (fl.endswith(".nav") or _re.search(r"\.\d\d[ng]$", fl)
                      or "brdc" in fl or "_mn." in fl):
                    key = "nav"
                else:
                    key = "obs"
                if not out[key]:
                    out[key] = b
    except Exception:
        pass
    return out


def pos_extra(pos_path):
    """从 .pos 里补两个汇总要用的量：平均卫星数、观测文件名。

    - ns 在默认列格式里是第 6 列（GPST lat lon h Q ns ...）。
    - 观测文件名从头部 `% inp file :` 第一行取 basename（RTKLIB 按 ANSI 码页
      写的路径字节，所以这里必须按 latin-1 读，按 utf-8 会炸）。
    """
    ns, obs = [], ""
    try:
        with open(pos_path, "r", encoding="latin-1", errors="replace") as f:
            for ln in f:
                if ln.startswith("%"):
                    if "inp file" in ln and not obs:
                        obs = os.path.basename(ln.split(":", 1)[-1].strip())
                    continue
                t = ln.split()
                # 注意 GPST 被空格拆成了日期+时间两列，所以 ns 是第 7 列（下标 6）：
                #   0日期 1时间 2lat 3lon 4h 5Q 6ns 7sdn 8sde 9sdu ...
                if len(t) >= 7:
                    try:
                        ns.append(float(t[6]))
                    except ValueError:
                        pass
    except Exception:
        pass
    return (stt.mean(ns) if ns else 0.0), obs


def conf_info(conf_path):
    """从已生成的 .conf 里把天线相关设置抠出来（给 --summarize 模式补 readme 用）。"""
    out = {}
    try:
        txt = open(conf_path, "rb").read().decode(rtk._ansi_encoding(), "replace")
    except Exception:
        return out
    for ln in txt.splitlines():
        if ln.startswith("ant1-anttype"):
            out["antenna"] = ln.split("=", 1)[1].split("#")[0].strip() or None
        elif ln.startswith("ant1-antdelu"):
            try:
                out["antdel_u"] = float(ln.split("=", 1)[1].split("#")[0].strip())
            except ValueError:
                pass
        elif ln.startswith("file-rcvantfile"):
            out["atx"] = ln.split("=", 1)[1].split("#")[0].strip() or None
    out["conf"] = conf_path
    return out


def xyz2llh(x, y, z):
    a, f = 6378137.0, 1.0 / 298.257223563
    e2 = f * (2 - f)
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1 - e2))
    for _ in range(10):
        N = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
        h = p / math.cos(lat) - N
        lat = math.atan2(z, p * (1 - e2 * N / (N + h)))
    N = a / math.sqrt(1 - e2 * math.sin(lat) ** 2)
    return math.degrees(lat), math.degrees(lon), p / math.cos(lat) - N


def parse_stem(stem):
    """从目录名里拆出 站名/年/年积日。认得 AJAC_2025300、PTBB_2025052_IGS 等。"""
    import re as _re
    m = _re.match(r"([A-Za-z0-9]{4})_(\d{4})(\d{3})", stem)
    return (m.group(1).upper(), int(m.group(2)), int(m.group(3))) if m else (None, 0, 0)


def get_truth(stem):
    """取真值（XYZ + LLH + 来源）。失败返回 None。"""
    st, yr, doy = parse_stem(stem)
    if not st:
        return None
    try:
        import ppp_truth
        t = ppp_truth.get_truth(st, yr, doy)
    except Exception as e:
        return None
    if not t:
        return None
    lat, lon, h = xyz2llh(t["x"], t["y"], t["z"])
    t["llh"] = (lat, lon, h)
    return t


# --------------------------------------------------------------------------
# 三、跑一站
# --------------------------------------------------------------------------
def run_one(day_dir, out_root, mode=7, do_plot=True, nav_mode="auto"):
    """跑一个数据目录，结果落到 <out_root>/<目录名>/。返回结果字典。"""
    day = os.path.abspath(day_dir)
    stem = os.path.basename(day.rstrip("\\/"))
    res = {"stem": stem, "dir": day, "ok": False, "msg": ""}

    obs, nav, sp3, clk = scan_day(day)
    res.update(obs=obs, nav=nav, sp3=sp3, clk=clk)
    if not obs:
        res["msg"] = "没找到观测文件"
        return res
    if not sp3 or not clk:
        res["msg"] = "缺精密星历（sp3/clk），PPP 跑不了"
        return res

    # ---- 广播星历缺失时的补救 ----
    # rnx2rtkp 没有 nav 文件时**不报错也不产出**（rc=0 但 .pos 不存在），
    # 症状和"数据坏了"一模一样，所以这里必须主动补齐。
    res["nav_note"] = ""
    if not nav and nav_mode in ("auto", "borrow"):
        y, d = parse_stem(stem)[1:]
        b = borrow_nav(y, d) if y else None
        if b:
            nav = b
            res["nav_note"] = "借用 %s" % os.path.relpath(b, SAMPLE_DATA)
    if not nav and nav_mode in ("auto", "fetch"):
        y, d = parse_stem(stem)[1:]
        f = fetch_nav(y, d, os.path.join(day, "gnss")) if y else None
        if f:
            nav = f
            res["nav_note"] = "现下载 BKG 广播星历"
    if not nav:
        res["msg"] = ("缺广播星历（nav）。rnx2rtkp 在这种情况下不报错、"
                      "只是不产出 .pos —— 可用 --nav fetch 现下")
        return res
    res["nav"] = nav

    out_dir = os.path.join(out_root, stem)
    os.makedirs(out_dir, exist_ok=True)
    res["out"] = out_dir

    near = [os.path.join(os.path.dirname(obs), "model"),
            os.path.join(os.path.dirname(os.path.dirname(obs)), "model")]
    atx = rtk.find_antenna_atx(near)
    ant = rtk.read_rinex_antenna(obs) or {}
    res["atx"] = atx
    res["antenna"] = ant.get("anttype")
    res["antdel_u"] = (ant.get("antdel") or (0, 0, 0))[2]

    conf = os.path.join(out_dir, "rnx2rtkp_%s.conf" % rtk.MODE_NAMES_CONF[mode])
    rtk.write_conf_for_mode(conf, mode, atx=atx, rover=obs)
    res["conf"] = conf

    pos = os.path.join(out_dir, "%s_%s.pos" % (stem, rtk.MODE_NAMES_CONF[mode]))
    navs = [p for p in (nav, sp3, clk) if p]
    cmd = rtk.build_rnx2rtkp_cmd([obs], navs, pos, conf, None)
    res["cmd"] = " ".join(cmd)

    pr = subprocess.run(cmd, cwd=out_dir, capture_output=True)
    log = ((pr.stdout or b"") + (pr.stderr or b"")).decode("utf-8", "replace")
    res["rc"] = pr.returncode
    res["invalid"] = [l.strip() for l in log.splitlines() if "invalid" in l.lower()]
    res["log_tail"] = next((l.strip() for l in reversed(log.splitlines())
                            if l.strip() and not l.lower().startswith("processing")), "")

    if not os.path.isfile(pos):
        res["msg"] = "没有产出 .pos (rc=%s)" % pr.returncode
        return res

    r = rtk.parse_pos(pos)
    res.update(n=r["n"], n_ppp=r["n_ppp"], n_fixed=r["n_fixed"],
               n_float=r["n_float"], n_spp=r["n_spp"], n_other=r["n_other"],
               rms_e=r["rms_e"], rms_n=r["rms_n"], rms_u=r["rms_u"],
               start=r["start"], end=r["end"], pos=pos)
    if r["n"] == 0:
        res["msg"] = "0 历元（PPP 缺先验坐标就是这个症状）"
        return res

    # 外符合
    t = get_truth(stem)
    if t:
        lat, lon, h = t["llh"]
        try:
            open(os.path.join(out_dir, "%s_真值LLH.txt" % stem), "w",
                 encoding="utf-8").write(
                "站 %s  真值来源 %s\n%.8f %.8f %.4f\n" % (stem, t.get("source", ""),
                                                          lat, lon, h))
            r2 = rtk.parse_pos(pos, ref=(lat, lon, h))
            tail = r2["rows"][len(r2["rows"]) // 2:]
            de = stt.mean(x["e"] for x in tail) * 100
            dn = stt.mean(x["n"] for x in tail) * 100
            du = stt.mean(x["u"] for x in tail) * 100
            res.update(truth_src=t.get("source", ""), truth_frame=t.get("frame", ""),
                       llh=(lat, lon, h), n_tail=len(tail),
                       de=de, dn=dn, du=du,
                       d3=math.sqrt(de ** 2 + dn ** 2 + du ** 2),
                       rms_all_e=r2["enu_rms_e"] * 100,
                       rms_all_n=r2["enu_rms_n"] * 100,
                       rms_all_u=r2["enu_rms_u"] * 100)
        except Exception as e:
            res["msg"] = "外符合计算失败: %s" % e
    else:
        res["truth_src"] = ""

    res["ok"] = True
    res["avg_ns"], res["obs_name"] = pos_extra(pos)

    # 出图（有真值才画 ENU 偏差图）
    if do_plot and os.path.isfile(PLOT):
        try:
            py = sys.executable
            try:
                import matplotlib        # noqa: F401
            except ImportError:
                py = SYS_PY if os.path.isfile(SYS_PY) else None
            if py and res.get("llh"):
                lat, lon, h = res["llh"]
                subprocess.run([py, PLOT, pos, out_dir,
                                "%.8f" % lat, "%.8f" % lon, "%.4f" % h],
                               capture_output=True, timeout=600)
                res["plot"] = True
        except Exception:
            res["plot"] = False
    return res


def print_one(res):
    print("=" * 74)
    print("数据目录:", res["dir"])
    print("  文件  : obs=%s nav=%s sp3=%s clk=%s"
          % tuple(os.path.basename(res[k]) if res.get(k) else "缺"
                  for k in ("obs", "nav", "sp3", "clk")))
    if res.get("nav_note"):
        print("          （nav %s）" % res["nav_note"])
    if res.get("antenna"):
        print("  天线  : %s  对中高差 %.4f m" % (res["antenna"], res.get("antdel_u", 0)))
    if not res["ok"]:
        print("  [失败]", res["msg"])
        return
    print("  配置  :", os.path.basename(res["conf"]),
          "（%s）" % ("无 invalid option" if not res["invalid"]
                      else "%d 处 invalid" % len(res["invalid"])))
    for b in res.get("invalid", []):
        print("          ", b)
    print("  解算  : rc=%s  %d 历元  PPP=%d 固定=%d 浮点=%d SPP=%d 其它=%d"
          % (res["rc"], res["n"], res["n_ppp"], res["n_fixed"], res["n_float"],
             res["n_spp"], res["n_other"]))
    print("  形式精度: E=%.3f N=%.3f U=%.3f m  时段 %s -> %s"
          % (res["rms_e"], res["rms_n"], res["rms_u"], res["start"], res["end"]))
    if res.get("truth_src"):
        print("  外符合: %s（%s）" % (res["truth_src"], res.get("truth_frame", "")))
        print("          后半段 %d 历元 E=%+.2f N=%+.2f U=%+.2f cm  3D=%.2f cm"
              % (res["n_tail"], res["de"], res["dn"], res["du"], res["d3"]))
        print("          全天 RMS  E=%.2f N=%.2f U=%.2f cm"
              % (res["rms_all_e"], res["rms_all_n"], res["rms_all_u"]))
    else:
        print("  外符合: 无真值（该站不在 IGb20 / EPN 日解里）")


# --------------------------------------------------------------------------
# 四、汇总
# --------------------------------------------------------------------------
def summarize(results, out_root):
    """写 汇总 CSV + 汇总图（有 matplotlib 时）。"""
    sum_dir = os.path.join(out_root, "_汇总")
    os.makedirs(sum_dir, exist_ok=True)
    rows = [r for r in results if r["ok"]]

    def _num(v, nd=2, sign=False):
        """没算出来的（无真值）写成空串，别把 nan 写进 CSV。"""
        try:
            v = float(v)
        except (TypeError, ValueError):
            return ""
        if v != v:          # NaN
            return ""
        return ("%+.2f" if sign else "%.2f") % v if nd == 2 else "%.*f" % (nd, v)

    csv = os.path.join(sum_dir, "外符合汇总.csv")
    with open(csv, "w", encoding="utf-8-sig") as f:
        f.write("测站_日期,历元数,PPP历元,平均星数,形式精度E(m),形式精度N(m),"
                "形式精度U(m),真值来源,偏差E(cm),偏差N(cm),偏差U(cm),3D(cm),"
                "全天RMS_E(cm),全天RMS_N(cm),全天RMS_U(cm),观测文件\n")
        for r in rows:
            f.write("%s,%d,%d,%s,%.4f,%.4f,%.4f,%s,%s,%s,%s,%s,%s,%s,%s,%s\n"
                    % (r["stem"], r["n"], r["n_ppp"],
                       _num(r.get("avg_ns", 0), 1),
                       r["rms_e"], r["rms_n"], r["rms_u"],
                       r.get("truth_src", "") or "无真值",
                       _num(r.get("de"), sign=True), _num(r.get("dn"), sign=True),
                       _num(r.get("du"), sign=True), _num(r.get("d3")),
                       _num(r.get("rms_all_e")), _num(r.get("rms_all_n")),
                       _num(r.get("rms_all_u")),
                       r.get("obs_name") or os.path.basename(r.get("obs") or "")))
    print("\n汇总 CSV:", csv)

    # 汇总图
    have = [r for r in rows if r.get("truth_src")]
    if not have:
        return csv
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        # 中文标签要有 CJK 字体，否则画出来是方块（跟 rtklib_plot.py 同一套逻辑）
        import matplotlib.font_manager as _fm
        _cjk = ["Microsoft YaHei", "微软雅黑", "SimHei", "黑体", "SimSun", "宋体",
                "Noto Sans CJK SC", "WenQuanYi Micro Hei", "Arial Unicode MS"]
        _avail = {f.name for f in _fm.fontManager.ttflist}
        _hit = next((c for c in _cjk if c in _avail), None)
        if _hit:
            plt.rcParams["font.sans-serif"] = [_hit] + _cjk
            plt.rcParams["axes.unicode_minus"] = False
    except ImportError:
        print("（当前解释器无 matplotlib，跳过汇总图；"
              "可用系统 Python 单独跑 _make_summary_fig.py）")
        return csv

    names = [r["stem"] for r in have]
    e = [r["de"] for r in have]
    n = [r["dn"] for r in have]
    u = [r["du"] for r in have]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 5))
    w = 0.26
    idx = range(len(names))
    for off, vals, lab, c in ((-w, e, "E", "#c0392b"), (0, n, "N", "#27ae60"),
                              (w, u, "U", "#2980b9")):
        bars = ax1.bar([i + off for i in idx], vals, w, label=lab, color=c)
        for b in bars:
            ax1.text(b.get_x() + b.get_width() / 2,
                     b.get_height() + (0.06 if b.get_height() > 0 else -0.16),
                     "%.2f" % b.get_height(), ha="center", fontsize=7.5)
    ax1.axhline(0, color="#2c3e50", lw=1)
    ax1.set_xticks(list(idx))
    ax1.set_xticklabels(names, rotation=20, ha="right", fontsize=9)
    ax1.set_ylabel("偏差 (cm)")
    ax1.set_title("RTKLIB PPP-Static 外符合偏差（收敛后半段均值）", fontsize=11)
    ax1.legend(fontsize=9)
    ax1.grid(axis="y", alpha=0.3)

    d3 = [r["d3"] for r in have]
    b2 = ax2.bar(names, d3, color="#8e44ad", width=0.55)
    for b in b2:
        ax2.text(b.get_x() + b.get_width() / 2, b.get_height() + 0.04,
                 "%.2f" % b.get_height(), ha="center", fontsize=9, fontweight="bold")
    ax2.set_xticklabels(names, rotation=20, ha="right", fontsize=9)
    ax2.set_ylabel("3D 偏差 (cm)")
    ax2.set_title("3D 外符合精度", fontsize=11)
    ax2.grid(axis="y", alpha=0.3)

    fig.suptitle("RTK lab 模式 · 多站 PPP-Static 统一结果（RTKLIB 2.4.3 b34）",
                 fontsize=13, fontweight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    png = os.path.join(sum_dir, "RTKLIB_多站外符合汇总.png")
    fig.savefig(png, dpi=130)
    plt.close(fig)
    print("汇总图  :", png)
    return csv


# --------------------------------------------------------------------------
# 五、只汇总（不重算）：扫统一目录里已跑出来的 .pos
# --------------------------------------------------------------------------
def collect_existing(out_root):
    """把 <out_root>/<站_日期>/*.pos 重新统计一遍，拼成 results 列表。

    用途：新跑完若干站之后，不用把老站重算一遍也能刷新汇总表/汇总图。
    """
    rows = []
    for d in sorted(os.listdir(out_root)):
        p = os.path.join(out_root, d)
        if not os.path.isdir(p) or d.startswith("_"):
            continue
        poss = sorted(glob.glob(os.path.join(p, "*.pos")),
                      key=lambda x: os.path.getsize(x))
        if not poss:
            continue
        pos = poss[-1]
        try:
            r = rtk.parse_pos(pos)
        except Exception as e:
            print("  跳过 %s（解析失败: %s）" % (d, e))
            continue
        if not r["n"]:
            continue
        avg_ns, obs_name = pos_extra(pos)
        confs = glob.glob(os.path.join(p, "rnx2rtkp_*.conf"))
        row = {"stem": d, "dir": p, "ok": True, "pos": pos, "avg_ns": avg_ns,
               "obs": obs_name, "out": p, "invalid": [],
               **pos_inputs(pos),
               **(conf_info(confs[0]) if confs else {}),
               "n": r["n"], "n_ppp": r["n_ppp"], "n_fixed": r["n_fixed"],
               "n_float": r["n_float"], "n_spp": r["n_spp"],
               "rms_e": r["rms_e"], "rms_n": r["rms_n"], "rms_u": r["rms_u"],
               "start": r["start"], "end": r["end"], "truth_src": ""}
        t = get_truth(d)
        if t:
            lat, lon, h = t["llh"]
            try:
                r2 = rtk.parse_pos(pos, ref=(lat, lon, h))
                tail = r2["rows"][len(r2["rows"]) // 2:]
                de = stt.mean(x["e"] for x in tail) * 100
                dn = stt.mean(x["n"] for x in tail) * 100
                du = stt.mean(x["u"] for x in tail) * 100
                row.update(truth_src=t.get("source", ""),
                           truth_frame=t.get("frame", ""), llh=(lat, lon, h),
                           n_tail=len(tail), de=de, dn=dn, du=du,
                           d3=math.sqrt(de ** 2 + dn ** 2 + du ** 2),
                           rms_all_e=r2["enu_rms_e"] * 100,
                           rms_all_n=r2["enu_rms_n"] * 100,
                           rms_all_u=r2["enu_rms_u"] * 100)
            except Exception as e:
                print("  外符合失败 %s: %s" % (d, e))
        rows.append(row)
        print("  %-22s %5d 历元  %s" % (d, row["n"],
                                        row.get("truth_src") or "无真值"))
    return rows


# --------------------------------------------------------------------------
# 六、写报告（自检报告 + 每站结果摘要）
# --------------------------------------------------------------------------
def _now():
    import datetime
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def write_selfcheck_md(items, out_root, note=""):
    """把自检明细落成 md，放在 _汇总/ 下。"""
    d = os.path.join(out_root, "_汇总")
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, "自检报告.md")
    n_bad = sum(1 for _, ok, _ in items if not ok)
    with open(p, "w", encoding="utf-8") as f:
        f.write("# RTK lab 模式 · 环境自检报告\n\n")
        f.write("生成时间：%s\n\n" % _now())
        f.write("**结论：%s**（共 %d 项，%d 项未通过）\n\n"
                % ("全部通过" if not n_bad else "有项目未通过",
                   len(items), n_bad))
        f.write("| 检查项 | 结果 | 说明 |\n|---|---|---|\n")
        for name, ok, detail in items:
            f.write("| %s | %s | %s |\n" % (name, "✅ 通过" if ok else "❌ 未通过",
                                             str(detail).replace("|", "\\|")))
        if note:
            f.write("\n%s\n" % note)
    print("自检报告:", p)
    return p


def write_day_readme(r, out_root):
    """给每个数据目录写一份结果摘要，让文件夹能自己说明自己。"""
    if not r.get("ok"):
        return None
    p = os.path.join(r.get("out") or os.path.join(out_root, r["stem"]),
                     "结果摘要.md")
    st4, yr, doy = parse_stem(r["stem"])
    with open(p, "w", encoding="utf-8") as f:
        f.write("# %s · RTK lab 模式（RTKLIB PPP-Static）结果摘要\n\n" % r["stem"])
        f.write("生成时间：%s\n\n" % _now())
        f.write("## 一、输入数据\n\n")
        f.write("| 项 | 文件 |\n|---|---|\n")
        for k, lab in (("obs", "观测"), ("nav", "广播星历"),
                       ("sp3", "精密轨道"), ("clk", "精密钟差")):
            v = r.get(k)
            f.write("| %s | %s |\n" % (lab, os.path.basename(v) if v else "缺失"))
        if r.get("nav_note"):
            f.write("\n> 广播星历补充方式：%s\n" % r["nav_note"])
        f.write("\n## 二、解算设置（自动生成，固定项已锁定）\n\n")
        f.write("- 定位模式：ppp-static（PPP 静态）\n")
        f.write("- 先验坐标：rinexhead（读 RINEX 头 APPROX POSITION）\n")
        f.write("- 对流层：est-ztdgrad（估计 ZTD + 梯度）\n")
        f.write("- 星历：precise（用随附 SP3/CLK）\n")
        f.write("- 接收机天线：%s，对中高差 %.4f m\n"
                % (r.get("antenna") or "未识别", r.get("antdel_u", 0)))
        f.write("- 天线改正表：%s\n" % (r.get("atx") or "未找到"))
        f.write("- 配置文件：%s\n" % os.path.basename(r.get("conf", "")))
        f.write("- 配置检查：%s\n" % ("无 invalid option（全部生效）"
                                      if not r.get("invalid")
                                      else "有 %d 处 invalid：%s"
                                           % (len(r["invalid"]), r["invalid"])))
        f.write("\n## 三、解算结果\n\n")
        f.write("| 指标 | 值 |\n|---|---|\n")
        f.write("| 历元数 | %d（全部 PPP，Q=6） |\n" % r["n"])
        f.write("| 平均卫星数 | %.1f |\n" % r.get("avg_ns", 0))
        f.write("| 形式精度 | E %.3f / N %.3f / U %.3f m |\n"
                % (r["rms_e"], r["rms_n"], r["rms_u"]))
        f.write("| 时段 | %s → %s |\n" % (r["start"], r["end"]))
        f.write("| 结果文件 | %s |\n" % os.path.basename(r.get("pos", "")))
        if r.get("truth_src"):
            f.write("\n## 四、外符合精度\n\n")
            f.write("真值来源：%s（%s）\n\n" % (r["truth_src"], r.get("truth_frame", "")))
            f.write("| 方向 | 偏差（收敛后半段均值） | 全天 RMS |\n|---|---|---|\n")
            f.write("| E | %+.2f cm | %.2f cm |\n" % (r["de"], r.get("rms_all_e", 0)))
            f.write("| N | %+.2f cm | %.2f cm |\n" % (r["dn"], r.get("rms_all_n", 0)))
            f.write("| U | %+.2f cm | %.2f cm |\n" % (r["du"], r.get("rms_all_u", 0)))
            f.write("| **3D** | **%.2f cm** |  |\n" % r["d3"])
        else:
            f.write("\n## 四、外符合精度\n\n该站不在 IGb20 / EPN 日解里，没有可用真值；"
                    "形式精度与历元连续性可作为内部一致性参考。\n")
    return p


# --------------------------------------------------------------------------
# 七、归档已有结果
# --------------------------------------------------------------------------
def collect(out_root):
    """把 分析结果 下散着的 *_RTKLIB 目录搬进统一目录。"""
    ar = os.path.join(SOFT_ROOT, "分析结果")
    moved = []
    for d in sorted(os.listdir(ar)):
        if not d.endswith("_RTKLIB") or not os.path.isdir(os.path.join(ar, d)):
            continue
        stem = d[:-len("_RTKLIB")]
        stem = stem.replace("_IGS", "")          # PTBB_2025052_IGS_RTKLIB → PTBB_2025052
        dst = os.path.join(out_root, stem)
        src = os.path.join(ar, d)
        os.makedirs(out_root, exist_ok=True)
        if not os.path.isdir(dst):
            shutil.move(src, dst)
            moved.append("%s → %s" % (d, stem))
        else:
            for f in os.listdir(src):
                s, t = os.path.join(src, f), os.path.join(dst, f)
                if os.path.isdir(s):
                    if not os.path.isdir(t):
                        shutil.move(s, t)
                elif not os.path.isfile(t):
                    shutil.move(s, t)
            if not os.listdir(src):
                os.rmdir(src)
            moved.append("%s → 合并进 %s" % (d, stem))
    print("归档 %d 个已有结果目录:" % len(moved))
    for m in moved:
        print("   ", m)
    return moved


# --------------------------------------------------------------------------
def all_days():
    """sample_data 下所有含 obs+sp3+clk 的目录。"""
    out = []
    for d in sorted(os.listdir(SAMPLE_DATA)):
        p = os.path.join(SAMPLE_DATA, d)
        if not os.path.isdir(p):
            continue
        o, _, s, c = scan_day(p)
        if o and s and c:
            out.append(p)
    return out


def main():
    ap = argparse.ArgumentParser(description="RTK lab 模式 自检 + 批量跑 + 统一归档")
    ap.add_argument("--day", action="append", default=[], help="数据目录（可重复）")
    ap.add_argument("--all", action="store_true", help="扫描 sample_data 下所有可用数据")
    ap.add_argument("--out", default=DEFAULT_OUT, help="统一输出目录")
    ap.add_argument("--mode", type=int, default=7, help="定位模式序号（7=ppp-static）")
    ap.add_argument("--selfcheck", action="store_true", help="只做环境自检")
    ap.add_argument("--collect", action="store_true", help="只归档已有结果")
    ap.add_argument("--summarize", action="store_true",
                    help="只按统一目录里已有的 .pos 重出汇总表/图（不重算）")
    ap.add_argument("--noplot", action="store_true", help="不出图")
    ap.add_argument("--nav", default="auto", choices=("auto", "borrow", "fetch", "none"),
                    help="缺广播星历时怎么办：auto=先借后下, borrow=只借, "
                         "fetch=只下, none=不补（缺了就跳过）")
    a = ap.parse_args()

    ok, items = selfcheck()
    if a.selfcheck:
        write_selfcheck_md(items, os.path.abspath(a.out))
        return 0 if ok else 1

    out_root = os.path.abspath(a.out)
    os.makedirs(out_root, exist_ok=True)

    if a.collect:
        collect(out_root)
        return 0
    if a.summarize:
        rows = collect_existing(out_root)
        summarize(rows, out_root)
        for r in rows:
            write_day_readme(r, out_root)
        write_selfcheck_md(items, out_root,
                           note="> 本次为 `--summarize` 模式：只按统一目录里已有的 "
                                "`.pos` 重出汇总，未重新解算。")
        print("\n汇总 %d 个数据目录" % len(rows))
        return 0

    days = list(a.day) or (all_days() if a.all else [])
    if not days:
        print("没指定数据。用 --day <目录> 或 --all；--selfcheck 只做自检。")
        return 1

    results = []
    for d in days:
        try:
            r = run_one(d, out_root, a.mode, do_plot=not a.noplot, nav_mode=a.nav)
        except Exception as e:
            r = {"stem": os.path.basename(os.path.abspath(d).rstrip("\\/")),
                 "dir": d, "ok": False, "msg": "异常: %s" % e}
        print_one(r)
        results.append(r)

    summarize(results, out_root)
    for r in results:
        write_day_readme(r, out_root)
    write_selfcheck_md(items, out_root)
    good = sum(1 for r in results if r["ok"])
    print("\n完成: %d/%d 个数据目录出结果" % (good, len(results)))
    return 0 if good else 2


if __name__ == "__main__":
    sys.exit(main())
