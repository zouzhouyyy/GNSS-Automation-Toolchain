# -*- coding: utf-8 -*-
r"""
rtklib_tools —— RTKLIB 命令行工具封装（子进程方式）
================================================================
把高须知宏(Tomoji Takasu)的 RTKLIB（纯 C 开源 GNSS 库）的命令行程序，
用 Python 的 subprocess 包起来，方便在 GREAT-PVT 启动器的 GUI 里直接调用，
复用现有「日志实时回显 / 结果预览」机制。

对应 RTKLIB 源码里的 C 程序：
  rnx2rtkp.c  -> 后处理定位（相对定位 / PPP / 单点），输出 .pos 解算结果
  convbin.c   -> 原始数据(RTCM/UBX/BIN)转 RINEX
  str2str.c   -> 数据流转发/转换（实时）
  rtkrcv.c    -> 实时定位服务（交互式，GUI 内只负责启动 + 显示日志）

本模块只做"命令怎么拼、结果怎么读"的纯逻辑，不直接碰 GUI。
GUI 那边（GREAT_PVT启动器.py）负责把拼好的命令喂给通用的 _start() 子进程机制。

官方下载（含 Windows 预编译 exe 的 bin/ 目录）：
  https://github.com/tomojitakasu/RTKLIB/releases/download/v2.4.3-b34/RTKLIB_2.4.3_b34.zip
下载后解压，把 GUI 里的「RTKLIB 目录」指向解压出来的 bin/ 即可。
"""

import os
import sys
import glob
import shutil
import locale

# 四个工具的默认可执行文件名（Windows 下是 .exe）
TOOLS = {
    "rnx2rtkp": "rnx2rtkp.exe",
    "convbin":  "convbin.exe",
    "str2str":  "str2str.exe",
    "rtkrcv":   "rtkrcv.exe",
}

# 官方下载地址（GUI 里「去下载」按钮会打开它）
DOWNLOAD_URL = "https://github.com/tomojitakasu/RTKLIB/releases/download/v2.4.3-b34/RTKLIB_2.4.3_b34.zip"
RELEASE_PAGE = "https://github.com/tomojitakasu/RTKLIB/releases/tag/v2.4.3-b34"

# 同一目录下的 mock 演示脚本（没装 RTKLIB 也能跑通全流程看效果）
MOCK_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mock_rnx2rtkp.py")
MOCK_TOUCH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mock_touch.py")


# ---------------------------------------------------------------------------
# 1) 目录探测：找到 RTKLIB 的 bin 目录（放那一堆 .exe 的地方）
# ---------------------------------------------------------------------------
def candidate_bin_dirs(explicit=None):
    """返回候选的 RTKLIB bin 目录列表（高优先级在前）。"""
    dirs = []
    if explicit:
        dirs.append(explicit)
    env = os.environ.get("RTKLIB_BIN")
    if env:
        dirs.append(env)
    # 软件根目录下的常见摆放
    try:
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    except Exception:
        base = ""
    if base:
        dirs += [
            os.path.join(base, "RTKLIB", "bin"),
            os.path.join(base, "RTKLIB", "app"),
            os.path.join(base, "RTKLIB"),
        ]
    # 常见安装位置（仅作搜索提示，找不到不会报错；均为通用路径，不写死某台机器）
    dirs += [r"C:\RTKLIB\bin",
             r"C:\Program Files\RTKLIB\bin"]
    # 去重、保序
    seen, out = set(), []
    for d in dirs:
        if d and d not in seen:
            seen.add(d)
            out.append(d)
    return out


def find_tool(tool, bin_dir=None):
    """返回某工具的绝对路径；找不到返回 None。"""
    if tool not in TOOLS:
        raise KeyError(f"未知工具: {tool}（可选 {list(TOOLS)}）")
    if bin_dir:
        p = os.path.join(bin_dir, TOOLS[tool])
        if os.path.isfile(p):
            return p
    for d in candidate_bin_dirs(bin_dir):
        p = os.path.join(d, TOOLS[tool])
        if os.path.isfile(p):
            return p
    # 退一步：在 PATH 里找
    return shutil.which(TOOLS[tool])


def find_all(bin_dir=None):
    """返回 {tool: path or None}，一次性看四个工具哪些可用。"""
    return {t: find_tool(t, bin_dir) for t in TOOLS}


def missing_tools(bin_dir=None):
    """返回缺失的工具名列表（用于 GUI 提示）。"""
    return [t for t, p in find_all(bin_dir).items() if not p]


# ---------------------------------------------------------------------------
# 2) 命令构造（纯函数，方便单测；真实 exe 路径由 find_tool 决定）
# ---------------------------------------------------------------------------
def rtklib_command(tool, bin_dir=None, mock=False, mock_arg=None):
    """返回运行某工具的 argv 前缀。mock 模式用 python 跑演示脚本。

    mock_arg: 部分工具在演示时需要"产出文件"的位置（如 convbin 的输出），
               通过 mock_touch.py 生成一个占位文件，让全流程不报错。
    """
    if mock:
        if tool == "rnx2rtkp":
            if not os.path.isfile(MOCK_SCRIPT):
                raise FileNotFoundError(f"找不到演示脚本：{MOCK_SCRIPT}")
            return [sys.executable, MOCK_SCRIPT]
        # convbin/str2str/rtkrcv 的演示：打印横幅，convbin 额外落一个占位输出
        if not os.path.isfile(MOCK_TOUCH):
            raise FileNotFoundError(f"找不到演示脚本：{MOCK_TOUCH}")
        if mock_arg:
            return [sys.executable, MOCK_TOUCH, mock_arg]
        return [sys.executable, MOCK_TOUCH, ""]
    exe = find_tool(tool, bin_dir)
    if not exe:
        raise FileNotFoundError(
            f"没找到 {TOOLS[tool]}。请在 GUI 里设置 RTKLIB 目录，\n"
            f"或下载官方包（{DOWNLOAD_URL}）解压后指向 bin/ 目录。")
    return [exe]


def build_rnx2rtkp_cmd(obs_files, nav_files=None, out_pos=None, conf=None,
                       options=None, bin_dir=None, mock=False):
    """构造 rnx2rtkp 命令行。

    语法: rnx2rtkp [-k conffile] [-o outfile] [options] rover_obs [base_obs] [nav ...]
      - 单点/PPP : 只给 rover_obs + nav（精密产品）
      - 相对定位 : rover_obs + base_obs + nav
    obs_files: list，第一个是流动站，第二个（可选）是基准站
    nav_files: list，星历/钟差/精密轨道（.nav/.sp3/.clk 等），可多个
    """
    if not obs_files:
        raise ValueError("rnx2rtkp 至少需要一个观测文件（流动站）")
    nav_files = list(nav_files or [])
    cmd = rtklib_command("rnx2rtkp", bin_dir=bin_dir, mock=mock)
    if conf:
        cmd += ["-k", conf]
    if out_pos:
        cmd += ["-o", out_pos]
    if options:
        cmd += list(options)
    cmd += list(obs_files)          # rover [base]
    cmd += list(nav_files)          # 星历放最后
    return cmd


def build_convbin_cmd(input_file, out_file=None, fmt="o", ts="", te="",
                      tint="", nav_sys="", bin_dir=None, mock=False):
    """构造 convbin 命令行。

    语法: convbin [-o out] [-r format] [-ts start] [-te end] [-ti tint]
                  [-s sys] input_file
    fmt(输入格式): o=RINEX OBS, n=RINEX NAV, r=RTCM2, c=RTCM3, s=SP3,
                   d=SBAS, m=MET, h=HERS, j=JAVAD, l=LEX, q=QZSS, k=NavSpark
    ts/te: 起止时刻 'yyyy/mm/dd hh:mm:ss'；tint: 采样间隔(秒)
    mock=True 时用演示脚本，并把 out_file 作为占位产物 touch 出来。
    """
    if not input_file:
        raise ValueError("convbin 需要输入文件")
    cmd = rtklib_command("convbin", bin_dir=bin_dir, mock=mock,
                         mock_arg=out_file if mock else None)
    if out_file:
        cmd += ["-o", out_file]
    if fmt:
        cmd += ["-r", fmt]
    if ts:
        cmd += ["-ts", ts]
    if te:
        cmd += ["-te", te]
    if tint:
        cmd += ["-ti", tint]
    if nav_sys:
        cmd += ["-s", nav_sys]
    cmd += [input_file]
    return cmd


def build_str2str_cmd(in_str, out_str, opts=None, bin_dir=None, mock=False):
    """构造 str2str 命令行。

    语法: str2str -in <input> -out <output> [options]
    in_str/out_str 形如:
      file://path
      serial://port:bps:parity:stop:bits:fct:raw
      tcpcli://host:port
      tcpsvr://:port
      ntrip://user:pass@host:port/mountpoint
    mock=True 时用演示脚本，out_str 仅作占位展示（str2str 是连续流，演示只打印横幅）。
    """
    if not in_str or not out_str:
        raise ValueError("str2str 需要输入流和输出流")
    # 演示模式：str2str 是连续数据流、没有"产出文件"，只打印横幅即可。
    # 若不传 mock_arg，演示脚本不会去创建占位文件（否则会拿 serial://... 当文件名报错）。
    cmd = rtklib_command("str2str", bin_dir=bin_dir, mock=mock)
    cmd += ["-in", in_str, "-out", out_str]
    if opts:
        cmd += list(opts)
    return cmd


def build_rtkrcv_cmd(conf, bin_dir=None, port=0, mock=False):
    """构造 rtkrcv 命令行（实时定位服务，交互式 start/stop）。

    语法: rtkrcv -s [-p port] -o conffile
    -s 表示以无界面(server)模式启动，之后需客户端发 start 命令才开始解算。
    mock=True 时用演示脚本打印横幅（不真起服务）。
    """
    if not conf:
        raise ValueError("rtkrcv 需要配置文件(.conf)")
    # 演示模式：rtkrcv 是常驻服务、结果由 conf 里的输出项决定，这里没有"产出文件"。
    # 不传 mock_arg，避免演示脚本把用户选的 .conf 当成占位产物去创建/改写。
    cmd = rtklib_command("rtkrcv", bin_dir=bin_dir, mock=mock)
    cmd += ["-s"]
    if port:
        cmd += ["-p", str(port)]
    cmd += ["-o", conf]
    return cmd


# ---------------------------------------------------------------------------
# 3) 结果解析：读 rnx2rtkp 产出的 .pos 文件
# ---------------------------------------------------------------------------
def parse_pos(pos_path, ref=None):
    """解析 RTKLIB .pos 解算结果文件。

    返回 dict:
      rows     : 每行一条记录(list of dict)
      n        : 有效历元数
      rms_e/n/u: 形式精度 RMS（STD East/North/Up，单位 m）
      e_max/n_max/u_max: 形式精度最大值
      n_fixed / n_float / n_spp / n_ppp / n_other: 各解类型历元数
      start / end : 首末历元时间字符串
    若给定参考坐标 ref=(lat0, lon0, h0)，额外计算真实 ENU 误差：
      enu_rms_e/n/u : 真实误差 RMS
      rows 里每项追加 e/n/u(真实误差)

    .pos 默认列（out-solformat=0）：
      time lat lon height Q ns sdn sde sdu sdne sdeu sdun age ratio
    其中 Q 按 RTKLIB 官方 solq（rtkcmn.h）：
      0=无解 1=固定解 2=浮点解 3=SBAS 4=DGPS 5=单点解(SPP) 6=PPP
    注意：rnx2rtkp 的 PPP 结果不管浮点还是固定都记 Q=6，**不能**靠 Q 区分 PPP
    的固定/浮点（要区分得看 ratio，或 GREAT-PVT flt 的第 17 列）。
    """
    rows = []
    with open(pos_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if line.startswith("%") or not line.strip():
                continue
            parts = line.split()
            if len(parts) < 14:
                continue
            try:
                date, t = parts[0], parts[1]
                lat = float(parts[2]); lon = float(parts[3]); h = float(parts[4])
                Q = int(float(parts[5])); ns = int(float(parts[6]))
                sdn = float(parts[7]); sde = float(parts[8]); sdu = float(parts[9])
                ratio = float(parts[13]) if len(parts) > 13 else 0.0
            except ValueError:
                continue
            rec = dict(time=date + " " + t, lat=lat, lon=lon, h=h,
                       Q=Q, ns=ns, sdn=sdn, sde=sde, sdu=sdu, ratio=ratio)
            rows.append(rec)

    n = len(rows)
    res = dict(rows=rows, n=n,
               rms_e=0.0, rms_n=0.0, rms_u=0.0,
               e_max=0.0, n_max=0.0, u_max=0.0,
               n_fixed=0, n_float=0, n_spp=0, n_ppp=0, n_other=0,
               start=rows[0]["time"] if rows else "",
               end=rows[-1]["time"] if rows else "")

    if n == 0:
        return res

    # 形式精度 RMS
    se = sum(r["sde"] ** 2 for r in rows) / n
    sn = sum(r["sdn"] ** 2 for r in rows) / n
    su = sum(r["sdu"] ** 2 for r in rows) / n
    res["rms_e"] = se ** 0.5
    res["rms_n"] = sn ** 0.5
    res["rms_u"] = su ** 0.5
    res["e_max"] = max(r["sde"] for r in rows)
    res["n_max"] = max(r["sdn"] for r in rows)
    res["u_max"] = max(r["sdu"] for r in rows)

    # 解类型计数（RTKLIB 官方 solq 定义，rtkcmn.h）：
    #   0=无解 1=固定解 2=浮点解 3=SBAS 4=DGPS 5=单点解(SPP) 6=PPP
    for r in rows:
        if r["Q"] == 1:
            res["n_fixed"] += 1
        elif r["Q"] == 2:
            res["n_float"] += 1
        elif r["Q"] == 5:
            res["n_spp"] += 1
        elif r["Q"] == 6:
            res["n_ppp"] += 1
        else:                      # 0 无解 / 3 SBAS / 4 DGPS
            res["n_other"] += 1

    # 若给了参考坐标，算真实 ENU 误差
    if ref:
        lat0, lon0, h0 = ref
        R = 6378137.0
        import math
        ee = []; nn = []; uu = []
        for r in rows:
            d_phi = math.radians(r["lat"] - lat0)
            d_lam = math.radians(r["lon"] - lon0)
            east = R * math.cos(math.radians(lat0)) * d_lam
            north = R * d_phi
            up = r["h"] - h0
            r["e"], r["n"], r["u"] = east, north, up
            ee.append(east); nn.append(north); uu.append(up)
        res["enu_rms_e"] = (sum(x * x for x in ee) / n) ** 0.5
        res["enu_rms_n"] = (sum(x * x for x in nn) / n) ** 0.5
        res["enu_rms_u"] = (sum(x * x for x in uu) / n) ** 0.5

    return res


# ---------------------------------------------------------------------------
# 4) 默认配置文件（可选）：给 rnx2rtkp 一个能跑的起步 .conf
# ---------------------------------------------------------------------------
# 键名/取值都以 **RTKLIB 2.4.3 b34 实际认的** 为准（直接查 rnx2rtkp.exe 的字符串表
# 核实过）。踩过的坑，别再改回去：
#   1) 老 2.4.2 的 sol-filter / sol-niter / sol-rov-constr / sol-basestation
#      在 b34 里已经改成 pos2-niter 等；写上等于没写（静默忽略）。
#   2) pos1-elevation-mask 不是键名，高度角截断叫 pos1-elmask。
#   3) out-solformat 要写 llh/xyz/enu/nmea，写数字 0 会被拒；out-timeformat 也
#      改名成 out-timeform 了。
#   4) tropopt 的取值是 est-ztdgrad，不是 est-ztd-grad；写成后者会被判"非法值"
#      并**静默退化成 off**（连对流层模型都不用了，高程会差几十厘米）。
#   5) 值后面一定跟注释（"=值   # 说明"）。没有注释时行尾的 CR/LF 会被算进值里，
#      strcmp 匹配不上，同样退化成"非法值"。本文件在 Windows 上尽量按 LF 写。
#   6) 【最关键】PPP 模式必须给先验坐标，否则整站 0 历元（不是报错，是空 .pos）。
#      ant1-postype=rinexhead 表示"读 RINEX 头里的 APPROX POSITION XYZ"，最省事。
#   7) pos1-frequency 只认**数字** 1/2/3。官方随包发的 opts1~4.conf 里写的是
#      "l1+l2"，b34 照样回一句 invalid option value（默认值本来就是 2，所以不致命，
#      但日志会脏）。这里统一写 2。
#   8) 每个键都必须有 '='。漏等号的行（哪怕只是空值）会被报 invalid option。
#      空值也要写成 "pos1-exclsats      =   # ..."。
#   9) 天线方面还有两条硬规则：
#      a. ANTEX 必须是 igs14 一类老格式——b34 读不了 igs20_*.atx，会直接
#         "no sat ant pcv" 然后 rc=-1（详见 find_antenna_atx）。
#      b. 不填 ant1-anttype / ant1-antdel*，解出来的是**天线相位中心**，
#         高程系统性高出 6~22 cm（PTBB 实测 22.0 → 16.1 cm）。
#   10) 配置文件按**系统 ANSI 码页**落盘（中文 Windows = cp936）。b34 的 fopen
#       按 ANSI 解释路径字节，UTF-8 存的中文路径会变成乱码 → 找不到 atx →
#       与上面 (9a) 同样的 "no sat ant pcv" 崩法（详见 _write_conf）。
#   11) 末尾那段 file-* 是**固定文件**，跟测站和日期都无关，自动生成时已锁定：
#       antenna 表必须**含接收机天线**。只有卫星天线的那份（378 条全是
#       BLOCK IIA/IIR）照样跑得完、不报错，但接收机 PCV/PCO 一点没改，
#       高程比真值系统性高 16 cm（PTBB 实测 16.08 cm → 换 RTKLIB 自带的
#       完整版 data/ant/igs14.atx 后 -0.38 cm）。详见 fixed_model_files()。
DEFAULT_CONF = """\
# RTKLIB rnx2rtkp 配置（GREAT-PVT 启动器自动生成 · 键名对齐 2.4.3 b34）
# 想做 PPP：把 pos1-posmode 改成 ppp-static / ppp-kine，并把精密轨道/钟差
# (.sp3/.clk) 从界面「星历/钟差」一栏传进去；否则会因缺精密产品而解不出来。
# 注意：PPP 模式一定要留 ant1-postype = rinexhead（或用 llh 手填近似坐标），
#       否则 rnx2rtkp 会拿 (0,0,0) 当初值，产出的是**空 .pos**（0 历元）。

# ---- 定位模式 ----
pos1-posmode       =single          # (0:single,1:dgps,2:kinematic,3:static,4:movingbase,5:fixed,6:ppp-kine,7:ppp-static)
pos1-frequency     =2               # (1:l1,2:l1+l2,3:l1+l2+l5) b34 只认数字
pos1-soltype       =forward         # (0:forward,1:backward,2:combined)
pos1-elmask        =10              # (deg)
pos1-snrmask       =0               # (dBHz)
pos1-dynamics      =off             # (0:off,1:on)
pos1-tidecorr      =on              # (0:off,1:on)
pos1-ionoopt       =dual-freq       # (0:off,1:brdc,2:sbas,3:dual-freq,4:est-stec)
pos1-tropopt       =saas            # (0:off,1:saas,2:sbas,3:est-ztd,4:est-ztdgrad)
pos1-sateph        =brdc            # (0:brdc,1:precise,2:brdc+sbas,3:brdc+ssrapc,4:brdc+ssrcom)
pos1-exclsats      =                 # (prn ...) 等号不能省！
pos1-navsys        =1               # (1:gps+2:sbas+4:glo+8:gal+16:qzs+32:comp)

# ---- 滤波 / 解算 ----
pos2-armode        =off             # (0:off,1:continuous,2:instantaneous,3:fix-and-hold)
pos2-gloarmode     =off             # (0:off,1:on,2:autocal)
pos2-arthres       =3
pos2-arlockcnt     =0
pos2-arelmask      =0               # (deg)
pos2-arminfix      =10
pos2-aroutcnt      =5
pos2-maxage        =30              # (s)
pos2-slipthres     =0.05            # (m)
pos2-rejionno      =30              # (m)
pos2-rejgdop       =30
pos2-niter         =1
pos2-baselen       =0               # (m)
pos2-basesig       =0               # (m)

# ---- 输出 ----
out-solformat      =llh             # (0:llh,1:xyz,2:enu,3:nmea)
out-outhead        =on
out-outopt         =on
out-timesys        =gpst            # (0:gpst,1:utc,2:jst)
out-timeform       =hms             # (0:tow,1:hms)
out-timendec       =3
out-degform        =deg             # (0:deg,1:dms)
out-height         =ellipsoidal     # (0:ellipsoidal,1:geodetic)
out-solstatic      =all             # (0:all,1:single)
out-nmeaintv1      =0               # (s)
out-nmeaintv2      =0               # (s)
out-outstat        =off             # (0:off,1:residuals,2:state)

# ---- 观测权重 ----
stats-eratio1      =300
stats-eratio2      =300
stats-errphase     =0.003           # (m)
stats-errphaseel   =0.003           # (m)
stats-errphasebl   =0.003           # (m)
stats-errdoppler   =1               # (Hz)
stats-stdbias      =30              # (m)
stats-stdiono      =0.03            # (m)
stats-stdtrop      =0.3             # (m)
stats-prnaccelh    =1
stats-prnaccelv    =10
stats-clkstab      =5e-12           # (s/s)

# ---- 接收机天线（PPP 必须）----
# postype=rinexhead 表示近似坐标读 RINEX 头的 APPROX POSITION XYZ。
# 换成 llh 就要同时填 ant1-pos1/2/3（纬度/经度/高程），否则写 0,0,0 会 0 历元。
# 天线型号和对中差（RINEX 头的 ANT # / TYPE 与 ANTENNA: DELTA H/E/N）填上后，
# 解出来的才是**标石中心**；不填则输出的是天线相位中心，高程会高出十几厘米。
ant1-postype       =rinexhead       # (0:llh,1:xyz,2:single,3:posfile,4:rinexhead,5:rtcm)
ant1-anttype       =                # 如 LEIAR25.R4      LEIT
ant1-antdele       =0.0000          # (m)
ant1-antdeln       =0.0000          # (m)
ant1-antdelu       =0.0000          # (m)

# ---- 其它 ----
misc-timeinterp    =off             # (0:off,1:on)
misc-sbasatsel     =0               # (0:auto,1:all)
"""


# ---------------------------------------------------------------------------
# 4b) 按界面选的定位模式生成一份能直接跑的配置
# ---------------------------------------------------------------------------
# 为什么需要这个：rnx2rtkp 的**先验坐标默认是 (0,0,0)**。single/dgps 这类模式会
# 自己从观测里把坐标解出来，所以只用 `-p 7` 也能跑；但 PPP 系列（ppp-kine /
# ppp-static / ppp-fixed）必须在滤波前就有个像样的初值，否则卫星全在地平线以下，
# 结果是**一个空的 .pos（0 历元）而不是报错**——很容易被当成"数据有问题"。
# 实测（PTBB 2025-052）：只给 `-p 7` → 925 字节、0 历元；补上配置文件
# （ant1-postype=rinexhead）→ 2878 历元、外符合 3D 15.3 cm。
#
# 定位模式取值（conf 里写字符串，命令行 -p 写序号，两边一一对应）：
MODE_NAMES_CONF = ["single", "dgps", "kinematic", "static", "movingbase",
                   "fixed", "ppp-kine", "ppp-static", "ppp-fixed"]
# PPP 系列：这些模式下必须确保先验坐标可用
PPP_MODE_INDEXES = (6, 7, 8)

# ant1-postype / ant1-anttype / ant1-antdel* 已经写在 DEFAULT_CONF 里了，
# 这里只补 DEFAULT_CONF 没有的 file-* 段（天线表、海潮）。
CONF_ANT_STUB = ""


def build_conf_for_mode(mode_index, atx=None, blq=None, anttype=None, antdel=None):
    """按定位模式生成配置文本。

    mode_index: 与 MODE_NAMES_CONF 同序（也就是启动器下拉框的序号）。
    atx        : 天线改正表（ANTEX）。**必须是 IGS14 等老格式**——2.4.3 b34
                 解析不了 IGS20 版（igs20_2290.atx），会直接报
                 "no sat ant pcv" 然后退出。传 igs20 进去等于让程序崩，本函数
                 也做一层拦截（见 _is_new_atx）。
    blq        : 海潮负荷文件（BLQ 格式），可空。
    anttype    : 接收机天线型号（RINEX 头 ANT # / TYPE 里那串，如
                 "LEIAR25.R4      LEIT"）。填了才能做接收机 PCV/PCO 改正。
    antdel     : 天线对中差，**顺序是 (E, N, U)**（照 RTKLIB 的 ant1-antdel*，
                 不是 RINEX 的 H/E/N）。不填则输出的是天线相位中心，
                 实测 PTBB 高程会高出 5.9 cm（正好是 DELTA H）。
    """
    mode_index = int(mode_index)
    name = MODE_NAMES_CONF[mode_index]
    txt = DEFAULT_CONF
    # 换掉 pos1-posmode 那一行（保留行尾注释，别让 CR/LF 混进值里）
    old = "pos1-posmode       =single          #"
    if old in txt:
        txt = txt.replace(old, f"pos1-posmode       ={name:<15s}#", 1)
    else:
        txt = "\n".join(f"pos1-posmode       ={name}" if ln.startswith("pos1-posmode")
                        else ln for ln in txt.splitlines()) + "\n"

    if mode_index in PPP_MODE_INDEXES:
        # PPP 必须估对流层天顶延迟，否则高程差几十厘米（实测 38 cm → 22 cm）。
        # 精密星历/钟差是靠命令行传 SP3/CLK 进去的，但显式写上 sateph=precise
        # 更稳（某些 rnx2rtkp 版本靠这个开关决定要不要用精密轨道）。
        txt = (txt.replace("pos1-tropopt       =saas            #",
                           "pos1-tropopt       =est-ztdgrad     #", 1)
                  .replace("pos1-sateph        =brdc            #",
                           "pos1-sateph        =precise         #", 1))

    # 接收机天线：填型号 + 对中差，把结果从"天线相位中心"归算到"标石中心"。
    # ant1-anttype 那一行留白是 16 个空格宽的字段，填的时候按习惯左对齐补到 20 列
    # （RTKLIB 内部按前 20 字符取型号，多出来的空格无害）。对中差三个值必须
    # 贴着 '=' 写、保留 '#' 之后的注释，否则会被判非法值静默退化。
    if anttype:
        txt = txt.replace("ant1-anttype       =                #",
                          "ant1-anttype       =%-20s#" % anttype[:20], 1)
    if antdel:
        e, n, u = antdel
        txt = (txt.replace("ant1-antdele       =0.0000          #",
                           "ant1-antdele       =%-16.4f#" % e, 1)
                  .replace("ant1-antdeln       =0.0000          #",
                           "ant1-antdeln       =%-16.4f#" % n, 1)
                  .replace("ant1-antdelu       =0.0000          #",
                           "ant1-antdelu       =%-16.4f#" % u, 1))

    # ---- 固定文件：跟测站/日期无关，自动锁定，不用改 ----
    # 没传就自动问 fixed_model_files() 要（RTKLIB 自带那份带接收机天线的 igs14.atx）。
    # 注意 file-rcvantfile 一行都不能省：没有接收机 PCV/PCO，高程要差十几厘米。
    if atx is None or blq is None:
        fixed = fixed_model_files()
        atx = atx if atx is not None else fixed.get("file-rcvantfile")
        blq = blq if blq is not None else fixed.get("file-blqfile")

    extra = "\n# ---- 固定文件（与测站/日期无关，已自动锁定，一般不用改）----\n"
    if atx and not _is_new_atx(atx):
        extra += (f"file-satantfile    ={atx}\n"
                  f"file-rcvantfile    ={atx}\n")
    elif atx:
        extra += f"# {atx} —— b34 读不了 igs20 版 ANTEX，已忽略\n"
    if blq:
        extra += f"file-blqfile       ={blq}\n"
    return txt + CONF_ANT_STUB + extra


def _is_new_atx(path):
    """是不是 b34 读不了的那一代 ANTEX（igs20 命名，实测报 no sat ant pcv 退出）。

    注意不是"ANTEX 版本"问题：igs20_2290.atx 和 igs14.atx 头部都写 1.4，
    但只有 igs14 那份能被 b34 正常读出卫星 PCV。所以这里按文件名判断。
    """
    return "igs20" in os.path.basename(path).lower()


def read_rinex_antenna(obs_path):
    """从 RINEX 观测头里读测站天线型号和对中差。读不到返回 None。

    为什么要读：RTKLIB 解出来的是**天线相位中心**，要得到**标石中心**必须给
    天线型号（做 PCV/PCO 改正）和对中差（ARP 相对标石）。实测 PTBB 少填对中差
    高程就差 5.9 cm（正好等于 RINEX 头里的 DELTA H）。

    返回 dict(anttype="LEIAR25.R4      LEIT", antdel=(e, n, u), src=文件名)。
    列位置按 RINEX 规范：值在 1~60 列，标签在 61~80 列。
    """
    if not obs_path or not os.path.isfile(obs_path):
        return None
    anttype = ""
    antdel = None
    try:
        with open(obs_path, "rb") as f:
            for _ in range(200):                     # 头最多两百行，够了
                raw = f.readline()
                if not raw:
                    break
                try:
                    ln = raw.decode("latin-1")
                except Exception:
                    continue
                label = ln[60:80].strip().upper()
                if "END OF HEADER" in label:
                    break
                if label.startswith("ANT # / TYPE") or label.startswith("ANTENNA # / TYPE"):
                    anttype = ln[20:40].strip()
                elif label.startswith("ANTENNA: DELTA H/E/N"):
                    p = ln[:60].split()
                    if len(p) >= 3:
                        h, e, n = float(p[0]), float(p[1]), float(p[2])
                        antdel = (e, n, h)          # RTKLIB 的 order 是 E/N/U
    except Exception:
        return None
    if not anttype and antdel is None:
        return None
    return dict(anttype=anttype, antdel=antdel,
                src=os.path.basename(obs_path))


def _ansi_encoding():
    """系统 ANSI 码页（中文 Windows = cp936）。

    坑：`locale.getpreferredencoding(False)` 在 Python 处于 UTF-8 模式时返回
    'utf-8'（本机实测就是 'utf-8'，而 getencoding() 是 'cp936'），而 rnx2rtkp 的
    fopen 走的是 ANSI 码页，所以必须优先用 locale.getencoding()。
    """
    try:
        return locale.getencoding()          # Python 3.11+，不受 UTF-8 模式影响
    except AttributeError:
        return locale.getpreferredencoding(False) or "utf-8"


def _write_conf(path, text):
    """按**系统 ANSI 码页**写配置文件（中文 Windows = cp936/GBK），LF 行尾。

    两个必须遵守的点：

    1) 路径相关的项（file-satantfile / file-rcvantfile / file-blqfile）写的是
       绝对路径，rnx2rtkp 内部用 fopen 按 ANSI 码页解释这些字节。本项目路径带
       中文（例如含「论文」「调研报告」等字样的目录），若配置存成 UTF-8，GBK 解出来就是乱码 →
       fopen 找不到文件 → readpcv 返回 0 → 直接
           error : no sat ant pcv in ...
           sat antenna pcv read error: ...
       然后 rc=-1、**一个结果文件都不产出**。实测：同一份 igs14.atx，放 ASCII
       路径能跑、放中文路径必崩（两文件字节完全一致），只在编码上翻车。
    2) 值后面保留行尾注释。rnx2rtkp 按字符串比对取值，值尾部粘上 CR/LF 会被判
       "非法值"并**静默退化**（例如 pos1-tropopt 退化成 off，高程差几十厘米）。
    """
    enc = _ansi_encoding()
    try:
        data = text.encode(enc)
    except UnicodeEncodeError:
        data = text.encode("utf-8")
    with open(path, "wb") as f:
        f.write(data)
    return path


def write_conf_for_mode(path, mode_index, atx=None, blq=None,
                        anttype=None, antdel=None, rover=None):
    """按定位模式写配置文件。返回 path。

    rover: 传了 RINEX 观测文件路径的话，会自动从它的头里读天线型号和对中差
           （显式传入的 anttype / antdel 优先）。
    """
    if rover and (not anttype or not antdel):
        info = read_rinex_antenna(rover)
        if info:
            anttype = anttype or info.get("anttype")
            antdel = antdel or info.get("antdel")
    return _write_conf(path,
                       build_conf_for_mode(mode_index, atx, blq, anttype, antdel))


def _bin_to_root(bin_dir):
    """把 .../RTKLIB/bin 还原成 .../RTKLIB（它下面才有 data/ant 等模型文件）。"""
    b = bin_dir.replace("/", os.sep).rstrip("\\")
    return os.path.dirname(b) if os.path.basename(b).lower() == "bin" else b


def _has_receiver_antennas(path):
    """判断 ANTEX 里有没有**接收机**天线（光有卫星天线的那份会造成 16 cm 高程偏差）。

    踩过的坑：搜到的 igs14.atx 有 378 条，但全是 BLOCK IIA/IIR 这类**卫星**天线，
    一条接收机的都没有。用它解 PPP：能跑、不报错、历元数正常，只是
    **接收机 PCV/PCO 完全没改正**，高程比 EPN 真值系统性高 16 cm（PTBB 实测）。
    RTKLIB 自带的 data/ant/igs14.atx 有 708 条（含 TRM59900.00 SCIS、
    LEIAR25.R4 LEIT），换上去高程偏差立刻回到 0.4 cm 量级。

    判据：START OF ANTENNA 的下一行是 "TYPE / SERIAL NO"，
    21~40 列写着卫星号（G032/E101 这种）的就是卫星天线。
    18 MB 的文件读一遍约 0.2 s，所以结果只在首次调用时算。
    """
    import re as _re
    try:
        data = open(path, "rb").read()
    except Exception:
        return False
    pat = _re.compile(rb"START OF ANTENNA")
    n_rx = 0
    for m in pat.finditer(data):
        j = data.find(b"\n", m.end())
        if j < 0:
            break
        k = data.find(b"\n", j + 1)
        if k < 0:
            break
        serial = data[j + 1:k][20:40].strip()      # TYPE / SERIAL NO 的第 21~40 列
        if not _re.match(rb"^[GERCJIS]\d\d$", serial):
            n_rx += 1
    return n_rx > 0


_FIXED_CACHE = {}


def fixed_model_files(refresh=False):
    """返回**不用改**的那几个 RTKLIB file-* 项 -> 绝对路径。

    这些模型文件跟测站、跟日期都没关系，一份就够：
      file-satantfile / file-rcvantfile : 天线改正表（必须含接收机天线！）
      file-blqfile                      : 海潮负荷（有就挂上，没有就不写）
    生成任何配置时都会自动回填这几行（见 build_conf_for_mode），
    所以界面上不需要每次去挑模型文件。

    搜索顺序：RTKLIB 自己的 <RTKLIB根>/data/ant → <软件根>/model → <软件根>。
    RTKLIB 根目录是从 find_tool() 探测到的 bin 反推的，换台机器/换路径都自动跟上。
    """
    if _FIXED_CACHE and not refresh:
        return dict(_FIXED_CACHE)

    # RTKLIB 自带的 data/ant 排最前：那才是 b34 认的、且带接收机天线的完整版
    dirs = []
    exe = find_tool("rnx2rtkp")
    if exe:
        root = _bin_to_root(os.path.dirname(exe))
        dirs += [os.path.join(root, "data", "ant"), os.path.join(root, "data")]
    try:
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        dirs += [os.path.join(base, "model"), base]
    except Exception:
        base = ""

    # 收集所有候选 ANTEX（排除 igs20——b34 读不了），含接收机天线的优先
    cands = []
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for pat in ("*.atx", "*.ATX"):
            cands += glob.glob(os.path.join(d, pat))
    cands = [p for p in cands if not _is_new_atx(p)]
    ok = [p for p in cands if _has_receiver_antennas(p)]
    # 完整版里挑最大的（条目最全）；都不完整就退回任意一份，至少把卫星 PCO 补上
    pick = max(ok, key=os.path.getsize) if ok else (
        max(cands, key=os.path.getsize) if cands else None)

    out = {}
    if pick:
        out["file-satantfile"] = pick
        out["file-rcvantfile"] = pick
        out["_has_rx"] = True if ok else False
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for b in glob.glob(os.path.join(d, "*.blq")):
            out.setdefault("file-blqfile", b)
            break
        if "file-blqfile" in out:
            break

    _FIXED_CACHE.clear()
    _FIXED_CACHE.update(out)
    return dict(out)


def find_antenna_atx(search_dirs=None):
    """找一个 RTKLIB 2.4.3 b34 能读、**且带接收机天线**的 ANTEX。找不到返回 None。

    三条硬规则（全是踩过坑的）：
      1) 排除 igs20（igs20_*.atx，喂进去直接报 "no sat ant pcv" 退出）。
      2) 必须含**接收机**天线。只有卫星天线的那份能跑完但接收机 PCV/PCO 没改正，
         高程系统性偏 16 cm（PTBB 实测 16.08 → 换全表后 -0.38 cm）。
      3) RTKLIB 安装目录下的 data/ant 优先——官方自带那份正好满足 1+2。
    搜索顺序：调用方给的目录 → fixed_model_files() 的结果 → <软件根>/model → <软件根>。
    """
    fixed = fixed_model_files()
    preferred = [p for p in (fixed.get("file-rcvantfile"),) if p]
    dirs = list(search_dirs or [])
    try:
        base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        dirs += [os.path.join(base, "model"), base]
    except Exception:
        pass
    cands = []
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for pat in ("*.atx", "*.ATX"):
            cands += glob.glob(os.path.join(d, pat))
    cands = [p for p in cands if not _is_new_atx(p)]
    ok = [p for p in cands if _has_receiver_antennas(p)]
    for src in (preferred, ok, cands):
        if src:
            return max(src, key=os.path.getsize) if len(src) > 1 else src[0]
    return None


def write_default_conf(path):
    """写一份默认 .conf 到 path（已存在则不改，返回是否新建）。

    按系统 ANSI 码页落盘，理由见 _write_conf：rnx2rtkp 是按 ANSI 码页
    解释配置里路径字节的，UTF-8 会让带中文的路径失效。

    这份默认配置同样会带上固定好了的模型文件（天线表等），所以拿去直接跑
    就有接收机 PCV 可查，不会出现"能跑但高程差十几厘米"的半拉子结果。
    """
    if os.path.isfile(path):
        return False
    _write_conf(path, build_conf_for_mode(0))
    return True


if __name__ == "__main__":
    # 简单的自检：打印探测结果
    print("候选 bin 目录:")
    for d in candidate_bin_dirs():
        print("  ", d)
    print("\n工具探测:")
    for t, p in find_all().items():
        print(f"  {t:9s}: {p or '缺失'}")
