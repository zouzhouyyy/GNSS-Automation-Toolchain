# -*- coding: utf-8 -*-
"""
pyrtk_gnss.py —— 纯 Python 的 GNSS 单点定位（SPP）引擎
=========================================================
不用下载、不用编译 RTKLIB，装了 Python 就能跑，零第三方依赖。
算法参照 RTKLIB 的 rnx2rtkp（单点定位部分）与 GPS ICD-200 的广播星历。

能做什么：
  * 解析 RINEX 2 / RINEX 3 观测文件（自动识别版本，只看内容不看扩展名）
  * 解析 RINEX 2 / RINEX 3 的 GPS 广播星历（.nav / .25n / .*n）
  * 广播星历算卫星位置与钟差（Kepler 轨道 + 地球自转改正 + TGD + 相对论）
  * Klobuchar 电离层改正（用导航文件头的 ION ALPHA/BETA）+ Saastamoinen 对流层改正
  * 伪码单点定位：迭代加权最小二乘，高度角定权，输出方差-协方差
  * 输出 RTKLIB 同格式 .pos 结果文件（可直接被 rtklib_plot.py 出图）

和 RTKLIB 的差距（写论文要如实说明）：
  * 只有伪码 SPP（无载波相位、无 RTK 双差、无 PPP 模糊度固定），平面精度约 1~3 m
  * 只支持导航文件里有的系统（本项目数据只有 GPS 广播星历，故只解 GPS）
  * 没有精密星历/钟差、潮汐、天线相位中心、相位缠绕等厘米级改正
"""

import math
import os
import re
import datetime

# ---------------- 常量 ----------------
CLIGHT = 299792458.0            # 光速 m/s
MU_GPS = 3.9860050E14           # GPS 地心引力常数 m^3/s^2
OMEGA_E = 7.2921151467E-5       # 地球自转角速度 rad/s
PI = math.pi
WGS84_A = 6378137.0
WGS84_F = 1.0 / 298.257223563
F_L1 = 1575.42E6
F_L2 = 1227.60E6
D2R = PI / 180.0
R2D = 180.0 / PI

GPS_EPOCH = datetime.datetime(1980, 1, 6, 0, 0, 0)

# RTKLIB 的解类型定义（solution.h SOLQ_*），务必与官方一致
SOLQ = {0: "无效", 1: "RTK固定", 2: "RTK浮点", 3: "SBAS",
        4: "DGPS", 5: "单点SPP", 6: "PPP", 7: "DR"}


# ---------------- 小工具 ----------------
def _ford(s):
    """Fortran 风格浮点（1.234D-05）→ float。空串按 0 处理。"""
    s = (s or "").strip()
    if not s:
        return 0.0
    try:
        return float(s.replace("D", "E").replace("d", "e"))
    except ValueError:
        return 0.0


def _field(line, a, b):
    """按列宽取字段（行不够长时返回空串）。"""
    if line is None:
        return ""
    return line[a:b] if len(line) > a else (line[a:] if len(line) > 0 else "")


def ymdhms_to_gpst(y, mo, d, h, mi, se):
    """历元（按 GPS 系统时解释）→ (GPS周, 周内秒)。"""
    base = datetime.datetime(int(y), int(mo), int(d), int(h), int(mi))
    dt = base - GPS_EPOCH
    total = dt.days * 86400.0 + dt.seconds + float(se) + (dt.microseconds / 1e6)
    week = int(math.floor(total / 604800.0))
    return week, total - week * 604800.0


def gpst_to_utc(week, sow, leap=18):
    """GPS 周/周内秒 → UTC datetime（默认闰秒 18s，即 2017 年至今）。"""
    total = week * 604800.0 + sow - leap
    return GPS_EPOCH + datetime.timedelta(seconds=total)


def ecef2llh(x, y, z):
    """ECEF XYZ → (lat_deg, lon_deg, h_m)。"""
    a = WGS84_A
    e2 = WGS84_F * (2.0 - WGS84_F)
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p) if p > 1e-9 else (PI / 2 if z >= 0 else -PI / 2)
    for _ in range(12):
        sl = math.sin(lat)
        N = a / math.sqrt(1.0 - e2 * sl * sl)
        h = p / math.cos(lat) - N if abs(math.cos(lat)) > 1e-12 else abs(z) - a
        newlat = math.atan2(z, p * (1.0 - e2 * N / (N + h)))
        if abs(newlat - lat) < 1e-14:
            lat = newlat
            break
        lat = newlat
    sl = math.sin(lat)
    N = a / math.sqrt(1.0 - e2 * sl * sl)
    h = p / math.cos(lat) - N if abs(math.cos(lat)) > 1e-12 else abs(z) - a
    return lat * R2D, lon * R2D, h


def llh2ecef(lat_deg, lon_deg, h):
    """(lat_deg, lon_deg, h_m) → ECEF XYZ。"""
    a = WGS84_A
    e2 = WGS84_F * (2.0 - WGS84_F)
    lat = lat_deg * D2R
    lon = lon_deg * D2R
    sl, cl = math.sin(lat), math.cos(lat)
    N = a / math.sqrt(1.0 - e2 * sl * sl)
    return [(N + h) * cl * math.cos(lon),
            (N + h) * cl * math.sin(lon),
            (N * (1.0 - e2) + h) * sl]


def enu_matrix(lat_deg, lon_deg):
    """ECEF → ENU 的旋转矩阵（3x3）。"""
    sl, cl = math.sin(lat_deg * D2R), math.cos(lat_deg * D2R)
    so, co = math.sin(lon_deg * D2R), math.cos(lon_deg * D2R)
    return [[-so, co, 0.0],
            [-sl * co, -sl * so, cl],
            [cl * co, cl * so, sl]]


def mat_inv(Ain, n):
    """高斯-约当法求 n 阶方阵逆；奇异则返回 None。"""
    A = [list(Ain[i]) + [1.0 if i == j else 0.0 for j in range(n)]
         for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(A[r][col]))
        if abs(A[piv][col]) < 1e-30:
            return None
        if piv != col:
            A[col], A[piv] = A[piv], A[col]
        pv = A[col][col]
        A[col] = [v / pv for v in A[col]]
        for r in range(n):
            if r == col:
                continue
            f = A[r][col]
            if f:
                A[r] = [A[r][k] - f * A[col][k] for k in range(2 * n)]
    return [row[n:] for row in A]


# ---------------- 广播星历 ----------------
class Eph(object):
    """一颗 GPS 卫星的一组广播星历参数。"""

    __slots__ = ("prn", "toe", "toc", "week", "toe_w", "iode", "iodc", "health",
                 "af0", "af1", "af2", "tgd", "ura",
                 "A", "e", "i0", "omeg0", "omega", "m0",
                 "dn", "odot", "idot", "cuc", "cus", "crc", "crs", "cic", "cis")

    def __init__(self):
        for k in self.__slots__:
            setattr(self, k, 0.0)
        self.prn = 0


def read_nav(path):
    """读 RINEX 2 / 3 的 GPS 导航电文。返回 (星历列表, 电离层参数8个, 闰秒)。"""
    ephs = []
    iono = [0.0] * 8
    leap = 18
    if not path or not os.path.isfile(path):
        return ephs, iono, leap

    with open(path, "r", errors="ignore") as f:
        lines = f.readlines()

    # ---- 头 ----
    i = 0
    ver = 2.0
    for i, ln in enumerate(lines):
        if "RINEX VERSION / TYPE" in ln:
            ver = float(_field(ln, 0, 9) or 2.0)
        if "ION ALPHA" in ln or "ION BETA" in ln:
            # 与列位无关：直接抓行内全部浮点记号（含 D/E 指数），兼容不同缩进的 RINEX
            _toks = re.findall(r"[-+]?\d+\.\d+[DdEe][-+]?\d+", ln)
            if "ION ALPHA" in ln:
                for _i in range(min(4, len(_toks))):
                    iono[_i] = _ford(_toks[_i])
            else:
                for _i in range(min(4, len(_toks))):
                    iono[4 + _i] = _ford(_toks[_i])
        elif "LEAP SECONDS" in ln:
            leap = int(_ford(_field(ln, 0, 6)) or 18)
        if "END OF HEADER" in ln:
            break
    i += 1

    # ---- 数据体 ----
    n = len(lines)
    while i < n:
        if not lines[i].strip():
            i += 1
            continue
        if ver >= 3.0:
            e = _parse_eph3(lines, i)
            step = 8
        else:
            e = _parse_eph2(lines, i)
            step = 8
        if e is not None:
            ephs.append(e)
        i += step
    return ephs, iono, leap


def _parse_eph2(lines, i):
    """解析 RINEX 2 的 8 行一组 GPS 星历。"""
    if i + 7 >= len(lines):
        return None
    try:
        l1 = lines[i].rstrip("\n")
        prn = int(_field(l1, 0, 2))
        y = int(_field(l1, 3, 5))
        y = y + 2000 if y < 80 else y + 1900
        mo = int(_field(l1, 6, 8)); dd = int(_field(l1, 9, 11))
        hh = int(_field(l1, 12, 14)); mm = int(_field(l1, 15, 17))
        ss = float(_field(l1, 18, 22))
        af0 = _ford(_field(l1, 22, 41))
        af1 = _ford(_field(l1, 41, 60))
        af2 = _ford(_field(l1, 60, 79))

        def g(ln, k):     # 数据行 2~8 的第 k 个字段（k=0..3）
            return _ford(_field(lines[i + ln], 3 + 19 * k, 3 + 19 * (k + 1)))

        e = Eph()
        e.prn = prn
        e.af0, e.af1, e.af2 = af0, af1, af2
        e.iode = g(1, 0); e.crs = g(1, 1); e.dn = g(1, 2); e.m0 = g(1, 3)
        e.cuc = g(2, 0); e.e = g(2, 1); e.cus = g(2, 2); e.A = g(2, 3) ** 2
        e.toe = g(3, 0); e.cic = g(3, 1); e.omeg0 = g(3, 2); e.cis = g(3, 3)
        e.i0 = g(4, 0); e.crc = g(4, 1); e.omega = g(4, 2); e.odot = g(4, 3)
        e.idot = g(5, 0)
        e.week = int(g(5, 2))
        e.ura = g(6, 0); e.health = int(g(6, 1) or 0); e.tgd = g(6, 2)
        e.iodc = g(6, 3)
        e.toc = ymdhms_to_gpst(y, mo, dd, hh, mm, ss)[1]
        # toe 需要与 TOC 同周（跨周时纠一下）
        toe = e.toe
        toc = e.toc
        if toe - toc > 302400:
            e.week -= 1
        elif toc - toe > 302400:
            e.week += 1
        if e.A <= 0 or e.health != 0:
            return None
        return e
    except Exception:
        return None


def _parse_eph3(lines, i):
    """解析 RINEX 3 的 8 行一组 GPS 星历（行1 为 'G18 2025 ...'）。"""
    if i + 7 >= len(lines):
        return None
    try:
        l1 = lines[i].rstrip("\n")
        if not l1.startswith("G"):
            return None
        prn = int(_field(l1, 1, 3))
        y = int(_field(l1, 4, 8)); mo = int(_field(l1, 9, 11))
        dd = int(_field(l1, 12, 14)); hh = int(_field(l1, 15, 17))
        mm = int(_field(l1, 18, 20)); ss = float(_field(l1, 21, 23))
        af0 = _ford(_field(l1, 23, 42))
        af1 = _ford(_field(l1, 42, 61))
        af2 = _ford(_field(l1, 61, 80))

        def g(ln, k):
            return _ford(_field(lines[i + ln], 4 + 19 * k, 4 + 19 * (k + 1)))

        e = Eph()
        e.prn = prn
        e.af0, e.af1, e.af2 = af0, af1, af2
        e.iode = g(1, 0); e.crs = g(1, 1); e.dn = g(1, 2); e.m0 = g(1, 3)
        e.cuc = g(2, 0); e.e = g(2, 1); e.cus = g(2, 2); e.A = g(2, 3) ** 2
        e.toe = g(3, 0); e.cic = g(3, 1); e.omeg0 = g(3, 2); e.cis = g(3, 3)
        e.i0 = g(4, 0); e.crc = g(4, 1); e.omega = g(4, 2); e.odot = g(4, 3)
        e.idot = g(5, 0); e.week = int(g(5, 2))
        e.ura = g(6, 0); e.health = int(g(6, 1) or 0); e.tgd = g(6, 2)
        e.iodc = g(6, 3)
        e.toc = ymdhms_to_gpst(y, mo, dd, hh, mm, ss)[1]
        if e.toe - e.toc > 302400:
            e.week -= 1
        elif e.toc - e.toe > 302400:
            e.week += 1
        e.toe_w = e.week
        if e.A <= 0 or e.health != 0:
            return None
        return e
    except Exception:
        return None


def select_eph(eph_list, prn, week, sow):
    """为指定卫星挑一组离观测时刻最近（且健康）的星历。"""
    best, best_dt = None, 1e18
    for e in eph_list:
        if e.prn != prn:
            continue
        dw = (week - e.week) * 604800.0
        dt = (sow + dw) - e.toe
        # toe 允许在观测时刻之后（播发提前量）
        if abs(dt) < best_dt:
            best, best_dt = e, abs(dt)
    if best is not None and best_dt > 4 * 3600.0:
        return None
    return best


def sat_pos_vel(e, week, sow):
    """广播星历算卫星 ECEF 位置(m) 与钟差(s)。返回 (xyz, dts, ek)。"""
    tk = (week - e.week) * 604800.0 + sow - e.toe
    A = e.A
    n0 = math.sqrt(MU_GPS / (A * A * A))
    n = n0 + e.dn
    mk = e.m0 + n * tk
    ek = mk
    for _ in range(30):
        ek_new = mk + e.e * math.sin(ek)
        if abs(ek_new - ek) < 1e-13:
            ek = ek_new
            break
        ek = ek_new
    sek, cek = math.sin(ek), math.cos(ek)
    vk = math.atan2(math.sqrt(1.0 - e.e * e.e) * sek, cek - e.e)
    phik = vk + e.omega

    du = e.cuc * math.cos(2.0 * phik) + e.cus * math.sin(2.0 * phik)
    dr = e.crc * math.cos(2.0 * phik) + e.crs * math.sin(2.0 * phik)
    di = e.cic * math.cos(2.0 * phik) + e.cis * math.sin(2.0 * phik)

    uk = phik + du
    rk = A * (1.0 - e.e * cek) + dr
    ik = e.i0 + di + e.idot * tk

    xp = rk * math.cos(uk)
    yp = rk * math.sin(uk)
    ok = e.omeg0 + (e.odot - OMEGA_E) * tk - OMEGA_E * e.toe

    x = xp * math.cos(ok) - yp * math.cos(ik) * math.sin(ok)
    y = xp * math.sin(ok) + yp * math.cos(ik) * math.cos(ok)
    z = yp * math.sin(ik)

    # 钟差：多项式 + 相对论 + TGD
    dts = e.af0 + e.af1 * tk + e.af2 * tk * tk
    dts += -4.442807633E-10 * e.e * math.sqrt(A) * sek   # 相对论改正（秒）
    dts -= e.tgd                                          # 群延迟（L1 伪码）
    return [x, y, z], dts, ek


# ---------------- 精密星历（SP3）----------------
class Sp3(object):
    """SP3 精密星历容器。data[prn] = [(sow, x, y, z, clk_us), ...]（位置 m，钟差 s）"""

    def __init__(self):
        self.data = {}
        self.week = 0
        self.interval = 900.0


def read_sp3(path):
    """读 SP3-a/b/c 精密星历。返回 Sp3 对象；读不到返回 None。"""
    if not path or not os.path.isfile(path):
        return None
    sp = Sp3()
    sats = []
    cur = None
    with open(path, "r", errors="ignore") as f:
        for ln in f:
            if ln.startswith("##"):
                try:
                    sp.week = int(ln[3:8])
                    sp.interval = float(ln[23:38] or 900.0)
                except Exception:
                    pass
            elif ln.startswith("+"):
                if not sats:
                    try:
                        nsat = int(ln[3:6])
                    except Exception:
                        nsat = 0
                    for k in range(nsat):
                        tok = ln[9 + 3 * k: 12 + 3 * k]
                        if tok[:1] == "G":
                            try:
                                sats.append(int(tok[1:3]))
                            except Exception:
                                pass
                for p in sats:
                    sp.data.setdefault(p, [])
            elif ln.startswith("*"):
                try:
                    y = int(ln[3:7]); mo = int(ln[8:10]); d = int(ln[11:13])
                    h = int(ln[14:16]); mi = int(ln[17:19])
                    s = float(ln[20:31])
                    w, sow = ymdhms_to_gpst(y, mo, d, h, mi, s)
                    cur = sow if sp.week == 0 else (
                        (w - sp.week) * 604800.0 + sow)
                except Exception:
                    cur = None
            elif ln[:2] == "PG" and cur is not None:
                try:
                    prn = int(ln[2:4])      # 'PG01' -> 01
                except Exception:
                    continue
                try:
                    x = float(ln[4:18]) * 1000.0
                    y = float(ln[18:32]) * 1000.0
                    z = float(ln[32:46]) * 1000.0
                    try:
                        c = float(ln[46:60]) * 1e-6      # 微秒 → 秒
                    except Exception:
                        c = 0.0
                    if abs(x) + abs(y) + abs(z) > 1e3:   # 过滤缺星(全 0)的占位
                        sp.data.setdefault(prn, []).append((cur, x, y, z, c))
                except Exception:
                    pass
    sp.data = {k: sorted(v) for k, v in sp.data.items() if v}
    return sp if sp.data else None


def _lagrange(times, vals, t, order=10):
    """对一组等间隔点做拉格朗日插值。"""
    n = len(times)
    if n == 0:
        return 0.0
    if n == 1:
        return vals[0]
    k = min(order, n)
    # 找离 t 最近的 k 个点（连续窗口）
    lo = 0
    best = min(range(n), key=lambda i: abs(times[i] - t))
    lo = max(0, min(best - k // 2, n - k))
    idx = range(lo, lo + k)
    res = 0.0
    for i in idx:
        term = vals[i]
        for j in idx:
            if j != i:
                term *= (t - times[j]) / (times[i] - times[j])
        res += term
    return res


def sp3_state(sp, prn, sow, order=10):
    """在给定时刻插值出卫星位置(m)与钟差(s)。返回 (xyz, dts) 或 None。"""
    if sp is None:
        return None
    pts = sp.data.get(prn)
    if not pts:
        return None
    times = [p[0] for p in pts]
    if sow < times[0] - 60 or sow > times[-1] + 60:
        return None
    x = _lagrange(times, [p[1] for p in pts], sow, order)
    y = _lagrange(times, [p[2] for p in pts], sow, order)
    z = _lagrange(times, [p[3] for p in pts], sow, order)
    c = _lagrange(times, [p[4] for p in pts], sow, min(order, 6))
    return [x, y, z], c


# ---------------- 大气改正 ----------------
IONO_DEFAULT = [0.1118E-07, -0.7451E-08, -0.5961E-07, 0.1192E-06,
                0.1167E+06, -0.2294E+06, -0.1311E+06, 0.1049E+07]


def klobuchar(sow, iono, lat_deg, lon_deg, az_deg, el_deg):
    """Klobuchar 电离层延迟（L1，米）。iono 为 8 参数；全零时用默认。"""
    if el_deg <= 0:
        return 0.0
    if not iono or all(abs(v) < 1e-15 for v in iono):
        iono = IONO_DEFAULT
    psi = 0.0137 / (el_deg / 180.0 + 0.11) - 0.022            # 地心角（半圈）
    phi = lat_deg / 180.0 + psi * math.cos(az_deg * D2R)
    phi = max(-0.416, min(0.416, phi))
    lam = lon_deg / 180.0 + psi * math.sin(az_deg * D2R) / math.cos(phi * PI)
    phi += 0.064 * math.cos((lam - 1.617) * PI)               # 地磁纬度（半圈）

    tt = 43200.0 * lam + sow
    tt -= math.floor(tt / 86400.0) * 86400.0                  # 归到 0~86400

    f = 1.0 + 16.0 * (0.53 - el_deg / 180.0) ** 3             # 倾斜因子
    amp = iono[0] + phi * (iono[1] + phi * (iono[2] + phi * iono[3]))
    per = iono[4] + phi * (iono[5] + phi * (iono[6] + phi * iono[7]))
    amp = amp if amp > 0.0 else 0.0
    per = per if per > 72000.0 else 72000.0
    x = 2.0 * PI * (tt - 50400.0) / per
    d = 5E-9 + amp * (1.0 + x * x * (-0.5 + x * x / 24.0)) if abs(x) < 1.57 else 5E-9
    return CLIGHT * f * d


def saastamoinen(lat_deg, h, el_deg, humi=0.7):
    """Saastamoinen 对流层天顶延迟投影到斜路径（米）。"""
    if el_deg <= 0 or h < -100.0 or h > 1e4:
        return 0.0
    hgt = h if h > 0.0 else 0.0
    pres = 1013.25 * (1.0 - 2.2557E-5 * hgt) ** 5.2568
    temp = 15.0 - 6.5E-3 * hgt + 273.16
    e = 6.108 * humi * math.exp((17.15 * temp - 4684.0) / (temp - 38.45))
    z = PI / 2.0 - el_deg * D2R
    cz = math.cos(z)
    if cz < 1e-6:
        return 0.0
    return 0.0022768 * pres / (1.0 - 0.00266 * math.cos(2.0 * lat_deg * D2R)
                               - 0.00028 * hgt) / cz


# ---------------- 观测文件 ----------------
class ObsHeader(object):
    def __init__(self):
        self.ver = 3.0
        self.approx = None       # [x,y,z] ECEF
        self.types = {}          # 系统字符 → 观测类型列表
        self.interval = 0.0
        self.leap = 18


def read_obs_header(path):
    """只读观测文件头（拿近似坐标和观测类型）。"""
    h = ObsHeader()
    cur = None
    with open(path, "r", errors="ignore") as f:
        for ln in f:
            if "END OF HEADER" in ln:
                break
            tag = ln[60:80].strip() if len(ln) > 60 else ""
            if "RINEX VERSION / TYPE" in ln:
                h.ver = float(_field(ln, 0, 9) or 3.0)
            elif "APPROX POSITION XYZ" in ln:
                try:
                    h.approx = [float(ln[0:14]), float(ln[14:28]), float(ln[28:42])]
                except Exception:
                    h.approx = None
            elif "# / TYPES OF OBSERV" in ln:
                # RINEX 2：'     7    L1    L2    C1 ...'，数量 I6，之后每 6 字符一个类型
                # 混合系统共用同一组类型，统一挂到 "*" 下
                try:
                    nty = int(ln[0:6])
                except Exception:
                    nty = 0
                tl = []
                for k in range(nty):
                    t = ln[6 + 6 * k: 6 + 6 * (k + 1)][4:6].strip()
                    if t:
                        tl.append(t)
                h.types["*"] = tl
            elif "SYS / # / OBS TYPES" in ln:
                if len(ln) > 3 and ln[0] != " ":
                    cur = ln[0]
                    try:
                        n = int(ln[3:6])
                    except Exception:
                        n = 0
                    h.types[cur] = ln[6:60].split()
                    h._need = (cur, n)
                elif cur:
                    h.types[cur] += ln[6:60].split()
            elif "INTERVAL" in ln:
                h.interval = _ford(_field(ln, 0, 10))
    for k in list(h.types.keys()):
        h.types[k] = [t for t in h.types[k] if t]
    return h


def iter_obs(path, want_sys="G"):
    """逐历元产出观测。返回 (week, sow, {prn: {code: value}})。

    只保留 want_sys 里的系统（默认 G=GPS）。
    """
    hdr = read_obs_header(path)
    types = hdr.types
    with open(path, "r", errors="ignore") as f:
        lines = f.readlines()

    # 定位数据起始行
    start = 0
    for i, ln in enumerate(lines):
        if "END OF HEADER" in ln:
            start = i + 1
            break

    i = start
    n = len(lines)
    while i < n:
        ln = lines[i]
        if not ln.strip():
            i += 1
            continue
        if hdr.ver >= 3.0:
            if not ln.startswith(">"):
                i += 1
                continue
            # > yyyy mm dd hh mm ss.sssssss flag nsat [clock]
            p = ln.split()
            try:
                y, mo, dd = int(p[1]), int(p[2]), int(p[3])
                hh, mm = int(p[4]), int(p[5])
                ss = float(p[6])
                flag = int(p[7]) if len(p) > 7 else 0
                nsat = int(p[8]) if len(p) > 8 else 0
            except Exception:
                i += 1
                continue
            i += 1
            if flag not in (0, 1):
                # 异常历元：往后一直跳到下一个历元头
                while i < n and not lines[i].startswith(">"):
                    i += 1
                continue
            week, sow = ymdhms_to_gpst(y, mo, dd, hh, mm, ss)
            sats = {}
            seen = 0
            while seen < nsat and i < n:
                sl = lines[i].rstrip("\n")
                if sl[:1] == ">":
                    break
                i += 1
                if len(sl) < 3:
                    continue
                sysc = sl[0]
                try:
                    prn = int(sl[1:3])
                except Exception:
                    continue
                seen += 1
                tl = types.get(sysc, [])
                nline = max(1, (len(tl) + 4) // 5) if tl else 1
                vals = _obs_floats(sl[3:])
                # 续行：既不是新历元、也不是下一颗卫星的开头，就并入当前卫星
                # （有的软件把一颗星所有观测写在一行，有的分多行，这里两种都能吃）
                for _k in range(nline - 1):
                    if i >= n:
                        break
                    nxt = lines[i]
                    if nxt[:1] == ">" or _is_sat_line(nxt):
                        break
                    i += 1
                    vals += _obs_floats(nxt)
                if sysc in want_sys:
                    sats[prn] = {tl[j]: vals[j] for j in range(min(len(tl), len(vals)))}
            yield week, sow, sats
        else:
            # RINEX 2：历元行 + 卫星列表行 + 观测行
            if len(ln) < 29:
                i += 1
                continue
            # 列位（RINEX 2.11）：年[0:3] 月[3:6] 日[6:9] 时[9:12] 分[12:15]
            #                   秒[15:26] F11.7 历元标志[26:29] 卫星数[29:32] 卫星列表[32:]
            if len(ln) < 32 or ln[29:32].strip() == "":
                i += 1
                continue
            try:
                y = int(ln[0:3]); mo = int(ln[3:6]); dd = int(ln[6:9])
                hh = int(ln[9:12]); mm = int(ln[12:15]); ss = float(ln[15:26])
                flag = int(ln[26:29] or 0)
                nsat = int(ln[29:32])
            except Exception:
                i += 1
                continue
            if nsat <= 0 or nsat > 99:
                i += 1
                continue
            i += 1
            # 卫星列表：前 12 颗就在历元行本身的 [32:] 处，超出的在续行（也从 32 列起）
            def _take_sats(seg):
                for k in range(0, len(seg), 3):
                    tok = seg[k:k + 3].strip()
                    if len(tok) >= 2:
                        sats_need.append(tok)
            sats_need = []
            _take_sats(ln[32:])
            while len(sats_need) < nsat and i < n:
                sl = lines[i].rstrip("\n")
                # 续行特征：前 32 列是空白，32 列之后才是卫星号
                if sl[:32].strip() or not sl[32:].strip():
                    break
                i += 1
                _take_sats(sl[32:])
            if flag not in (0, 1):
                continue
            week, sow = ymdhms_to_gpst(y if y > 1900 else (y + 2000 if y < 80 else y + 1900),
                                       mo, dd, hh, mm, ss)
            sats = {}
            for tok in sats_need[:nsat]:
                sysc = tok[0]
                try:
                    prn = int(tok[1:3])
                except Exception:
                    continue
                # RINEX 2 混合系统共用 "*" 下那一组类型
                tl = types.get(sysc) or types.get("*") or []
                nobs = len(tl)
                if sysc not in want_sys or nobs == 0:
                    nline = (nobs + 4) // 5 if nobs else 1
                    for _k in range(nline):
                        i += 1
                    continue
                nline = (nobs + 4) // 5
                vals = []
                for _k in range(nline):
                    if i >= n:
                        break
                    vals += _obs_floats(lines[i].rstrip("\n"))
                    i += 1
                sats[prn] = {tl[j]: vals[j] for j in range(min(len(tl), len(vals)))}
            yield week, sow, sats


_SAT_SYS = "GRESCJI"


def _is_sat_line(s):
    """判断一行是不是一颗新卫星的开头（如 'G13  ...' / 'E29  ...'）。"""
    return (len(s) >= 3 and s[0] in _SAT_SYS and s[1:3].isdigit())


def _obs_floats(s):
    """把一行 RINEX 观测值拆成浮点列表。

    标准写法是「F14.3 + LLI(1位) + 信号强度(1位)」，即每个观测值占 16 字符；
    少数软件省掉 LLI/强度写成纯 F14.3（每值 14 字符）。
    这里两种都试一遍，取能成功解析出更多有效值的那种。
    """
    def _cut(width):
        vals, ok = [], 0
        k = 0
        while k < len(s):
            v = s[k:k + width][:14].strip()
            try:
                f = float(v.replace("D", "E").replace("d", "e"))
                ok += 1
            except ValueError:
                f = 0.0
            vals.append(f)
            k += width
        return vals, ok
    a, oka = _cut(16)
    b, okb = _cut(14)
    return a if oka >= okb else b


# ---------------- 单点定位 ----------------
def pick_code(obs, prefs):
    """按优先级挑一个伪码观测值。"""
    for c in prefs:
        v = obs.get(c, 0.0)
        if v and v > 1e6 and v < 1e8:
            return c, v
    return None, 0.0


def spp(obs_path, nav_path, out_path=None, el_min=15.0,
        iono_mode="klob", trop=True, rej_thr=30.0, sys_sel="G",
        # 前面是 RINEX3 名，后面 C1/P1/P2 是 RINEX2 名
        code1=("C1C", "C1W", "C1P", "C1L", "C1X", "C1S", "C1", "P1"),
        code2=("C2W", "C2L", "C2X", "C2P", "C2C", "C2S", "C2I", "P2", "C2"),
        max_epoch=None, sp3_path=None, progress=None, log=None):
    """伪码单点定位。

    iono_mode: 'klob' 单频 Klobuchar | 'ifc' 双频无电离层组合 | 'off'
    sp3_path : 给了就用 SP3 精密星历/钟差（精度明显更好），不给则用广播星历
    返回 dict：{'rows': [...], 'pos': 文件, 'n': 历元数}
    """
    def _log(s):
        if log:
            log(s)

    sp3 = read_sp3(sp3_path) if sp3_path else None
    if sp3_path:
        _log("精密星历 SP3：%d 颗 GPS，间隔 %.0f s%s" % (
            len(sp3.data) if sp3 else 0,
            sp3.interval if sp3 else 0,
            "" if sp3 else "（读取失败，退回广播星历）"))

    ephs, iono, leap = read_nav(nav_path)
    if not ephs and not sp3:
        raise ValueError("导航文件里没读到可用星历：%s" % nav_path)
    if ephs:
        _log("广播星历 %d 组（GPS）" % len(ephs))

    hdr = read_obs_header(obs_path)
    if hdr.approx:
        x = list(hdr.approx)
        _log("测站近似坐标（取自观测文件头）: %.3f %.3f %.3f" % tuple(x))
    else:
        x = [0.0, 0.0, 0.0]
        _log("警告：观测文件头没有近似坐标，先用地心作初值迭代")

    rows = []
    n_epoch = 0
    n_ok = 0
    for week, sow, sats in iter_obs(obs_path, want_sys=sys_sel):
        n_epoch += 1
        if progress and n_epoch % 20 == 0:
            progress(n_epoch)
        if max_epoch and n_epoch > max_epoch:
            break
        if len(sats) < 4:
            continue

        lat, lon, h = ecef2llh(*x)
        used = []
        for prn in sorted(sats):
            obs = sats[prn]
            c1, P1 = pick_code(obs, code1)
            if c1 is None:
                continue
            if iono_mode == "ifc":
                c2, P2 = pick_code(obs, code2)
                if c2 is None:
                    continue
            if sp3 is not None:
                st = sp3_state(sp3, prn, sow)
                if st is None:
                    continue
                used.append((prn, None, obs, P1, st))
            else:
                e = select_eph(ephs, prn, week, sow)
                if e is None:
                    continue
                used.append((prn, e, obs, P1, None))

        if len(used) < 4:
            continue

        # 迭代加权最小二乘 + 逐历元离群值剔除（RTKLIB 风格）
        rejected = set()
        sol = None
        for _pass in range(4):
            pos = list(x)
            cdt = 0.0
            sol = None
            for _it in range(12):
                A, W, L = [], [], []
                lat, lon, h = ecef2llh(*pos)
                R = enu_matrix(lat, lon)
                keep = []
                for (prn, e, obs, P1, st) in used:
                    if prn in rejected:
                        continue
                    if st is not None:
                        xs, dts = st[0], st[1]      # SP3：位置已是 ITRF，钟差含相对论
                    else:
                        xs, dts, ek = sat_pos_vel(e, week, sow)
                    # 几何距离（发射历元近似）
                    rho0 = math.sqrt((xs[0] - pos[0]) ** 2 + (xs[1] - pos[1]) ** 2
                                     + (xs[2] - pos[2]) ** 2)
                    if rho0 < 1e3:
                        continue
                    # 地球自转改正（Sagnac）：广播星历算出的卫星位置在发射历元
                    # ECEF 框架，需绕 Z 轴转约 OMEGA_E*rho0/CLIGHT 到接收历元；
                    # SP3 精密星历/钟差已是接收历元框架，不能再转，否则过转 ~250m。
                    if st is None:
                        th = OMEGA_E * rho0 / CLIGHT
                        sx0 = xs[0] * math.cos(th) + xs[1] * math.sin(th)
                        sx1 = -xs[0] * math.sin(th) + xs[1] * math.cos(th)
                        xs[0], xs[1] = sx0, sx1

                    dx = xs[0] - pos[0]; dy = xs[1] - pos[1]; dz = xs[2] - pos[2]
                    rho = math.sqrt(dx * dx + dy * dy + dz * dz)
                    # 高度角/方位角
                    enu = [R[0][0] * dx + R[0][1] * dy + R[0][2] * dz,
                           R[1][0] * dx + R[1][1] * dy + R[1][2] * dz,
                           R[2][0] * dx + R[2][1] * dy + R[2][2] * dz]
                    eh = math.hypot(enu[0], enu[1])
                    el = math.atan2(enu[2], eh) * R2D
                    if el < el_min:
                        continue
                    az = math.atan2(enu[0], enu[1]) % (2 * PI)

                    P = P1
                    if iono_mode == "ifc":
                        # 双频无电离层组合 P = (f1²·P1 - f2²·P2) / (f1² - f2²)
                        _, P2 = pick_code(obs, code2)
                        P = ((F_L1 ** 2) * P1 - (F_L2 ** 2) * P2) / (F_L1 ** 2 - F_L2 ** 2)
                    elif iono_mode == "klob":
                        P -= klobuchar(sow, iono, lat, lon, az * R2D, el)
                    if trop:
                        P -= saastamoinen(lat, h, el)

                    # 观测方程：P = rho + cdt - c*dts
                    pred = rho + cdt - CLIGHT * dts
                    L.append(P - pred)
                    A.append([-dx / rho, -dy / rho, -dz / rho, 1.0])
                    w = math.sin(el * D2R) ** 2     # 高度角定权
                    W.append(w if w > 1e-6 else 1e-6)
                    keep.append(prn)

                if len(A) < 4:
                    sol = None
                    break
                N = [[0.0] * 4 for _ in range(4)]
                U = [0.0] * 4
                for k in range(len(A)):
                    a = A[k]; w = W[k]; l = L[k]
                    for r in range(4):
                        U[r] += w * a[r] * l
                        for c in range(4):
                            N[r][c] += w * a[r] * a[c]
                Ninv = mat_inv(N, 4)
                if Ninv is None:
                    sol = None
                    break
                d = [sum(Ninv[r][c] * U[c] for c in range(4)) for r in range(4)]
                pos = [pos[r] + d[r] for r in range(3)]
                cdt += d[3]
                resid = [L[k] - sum(A[k][r] * d[r] for r in range(4))
                         for k in range(len(A))]
                if abs(d[0]) + abs(d[1]) + abs(d[2]) < 1e-4 or _it == 11:
                    sol = (Ninv, keep, len(A), resid, d)
                    break
                sol = (Ninv, keep, len(A), resid, d)

            if sol is None:
                break
            Ninv, keep, ns, resid, d = sol
            # 离群值剔除：残差超阈值的卫星下一轮去掉（避免单颗坏星带偏整解）
            new_rej = [keep[k] for k in range(len(keep))
                       if abs(resid[k]) > rej_thr]
            if not new_rej:
                break
            if len(used) - len(rejected) - len(new_rej) < 4:
                break  # 剩下的不够 4 颗，保留当前解
            rejected.update(new_rej)

        if sol is None:
            continue
        lat, lon, h = ecef2llh(*pos)
        R = enu_matrix(lat, lon)
        # 协方差转到 ENU
        Qe = [[0.0] * 3 for _ in range(3)]
        for i in range(3):
            for j in range(3):
                s = 0.0
                for r in range(3):
                    for c in range(3):
                        s += R[i][r] * Ninv[r][c] * R[j][c]
                Qe[i][j] = s
        dof = max(1, ns - 4)
        s0 = math.sqrt(sum(r * r for r in resid) / dof) if resid else 0.0
        sde = s0 * math.sqrt(abs(Qe[0][0]))
        sdn = s0 * math.sqrt(abs(Qe[1][1]))
        sdu = s0 * math.sqrt(abs(Qe[2][2]))
        t = gpst_to_utc(week, sow, leap)
        rows.append({
            "t": t, "lat": lat, "lon": lon, "h": h,
            "Q": 5, "ns": ns,
            "sdn": sdn, "sde": sde, "sdu": sdu,
            "x": pos[0], "y": pos[1], "z": pos[2],
            "cdt": cdt, "s0": s0,
        })
        n_ok += 1
        x = pos

    # ---- 写 .pos ----
    if out_path:
        _write_pos(out_path, rows, obs_path, nav_path)
    return {"rows": rows, "pos": out_path, "n": n_ok, "n_epoch": n_epoch,
            "ion_alpha": iono, "leap": leap}


def _write_pos(path, rows, obs_path, nav_path):
    d = os.path.dirname(os.path.abspath(path))
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("% program   : pyRTK (纯 Python SPP)\n")
        f.write("%% inp file  : %s\n" % os.path.basename(obs_path or ""))
        f.write("%% nav file  : %s\n" % os.path.basename(nav_path or ""))
        f.write("%\n")
        f.write("% (lat/lon/height=WGS84/ellipsoidal,"
                " Q=1:fix,2:float,3:sbas,4:dgps,5:single,6:ppp)\n")
        f.write("%  UTC                     latitude(deg) longitude(deg)"
                "  height(m)   Q  ns   sdn(m)   sde(m)   sdu(m)  sdne(m)  sdeu(m)  sdun(m) age(s)  ratio\n")
        for r in rows:
            t = r["t"]
            f.write("%04d/%02d/%02d %02d:%02d:%06.3f  %11.7f %12.7f %9.4f  %d  %2d  %7.4f  %7.4f  %7.4f  %7.4f  %7.4f  %7.4f  %5.2f  %5.1f\n" % (
                t.year, t.month, t.day, t.hour, t.minute,
                t.second + t.microsecond / 1e6,
                r["lat"], r["lon"], r["h"], r["Q"], r["ns"],
                r["sdn"], r["sde"], r["sdu"], 0.0, 0.0, 0.0, 0.0, 0.0))
    return path


def summary(rows, ref_xyz=None):
    """统计：均值、RMS、与参考坐标的偏差。"""
    if not rows:
        return {}
    n = len(rows)
    mx = sum(r["x"] for r in rows) / n
    my = sum(r["y"] for r in rows) / n
    mz = sum(r["z"] for r in rows) / n
    lat, lon, h = ecef2llh(mx, my, mz)
    out = {"n": n, "x": mx, "y": my, "z": mz, "lat": lat, "lon": lon, "h": h}
    if ref_xyz:
        rx, ry, rz = ref_xyz
        rlat, rlon, _ = ecef2llh(rx, ry, rz)
        R = enu_matrix(rlat, rlon)
        errs = []
        for r in rows:
            d = [r["x"] - rx, r["y"] - ry, r["z"] - rz]
            e = [sum(R[i][k] * d[k] for k in range(3)) for i in range(3)]
            errs.append(e)
        out["rms_e"] = math.sqrt(sum(e[0] ** 2 for e in errs) / n)
        out["rms_n"] = math.sqrt(sum(e[1] ** 2 for e in errs) / n)
        out["rms_u"] = math.sqrt(sum(e[2] ** 2 for e in errs) / n)
        out["mean_e"] = sum(e[0] for e in errs) / n
        out["mean_n"] = sum(e[1] for e in errs) / n
        out["mean_u"] = sum(e[2] for e in errs) / n
        out["rms_3d"] = math.sqrt(out["rms_e"] ** 2 + out["rms_n"] ** 2 + out["rms_u"] ** 2)
    return out


# ---------------- 命令行 ----------------
def main(argv=None):
    import sys as _s
    argv = list(_s.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        print("用法: python pyrtk_gnss.py 观测文件 导航文件 [-o 输出.pos] "
              "[--el 15] [--iono klob|ifc|off] [--no-trop] [--ref x y z]")
        return 0
    obs = argv[0]
    nav = argv[1] if len(argv) > 1 else None
    out = None
    el = 15.0
    iono = "klob"
    trop = True
    ref = None
    i = 2
    while i < len(argv):
        a = argv[i]
        if a == "-o" and i + 1 < len(argv):
            out = argv[i + 1]; i += 2
        elif a == "--el" and i + 1 < len(argv):
            el = float(argv[i + 1]); i += 2
        elif a == "--iono" and i + 1 < len(argv):
            iono = argv[i + 1]; i += 2
        elif a == "--no-trop":
            trop = False; i += 1
        elif a == "--ref" and i + 3 < len(argv):
            ref = [float(argv[i + 1]), float(argv[i + 2]), float(argv[i + 3])]
            i += 4
        else:
            i += 1
    if out is None:
        stem = os.path.splitext(os.path.basename(obs))[0]
        out = os.path.join(os.path.dirname(os.path.abspath(obs)), stem + ".pos")

    def _p(n):
        if n % 200 == 0:
            print("  已处理 %d 历元…" % n)

    r = spp(obs, nav, out_path=out, el_min=el, iono_mode=iono,
            trop=trop, progress=_p, log=lambda s: print("  " + s))
    s = summary(r["rows"], ref)
    print("[完成] 历元 %d / 解算成功 %d" % (r["n_epoch"], r["n"]))
    if s:
        print("[结果] 平均位置  lat=%.7f  lon=%.7f  h=%.3f" % (s["lat"], s["lon"], s["h"]))
        if ref:
            print("[外符合] RMS  E=%.3f  N=%.3f  U=%.3f  |3D=%.3f m"
                  % (s["rms_e"], s["rms_n"], s["rms_u"], s["rms_3d"]))
    print("[输出] %s" % out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
