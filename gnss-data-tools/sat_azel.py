#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
sat_azel.py —— GNSS 卫星高度角 / 方位角计算程序
================================================================
用途：给我一个测站坐标 + 一份星历（SP3 精密星历 或 RINEX 广播星历），
      程序就能算出任意时刻每颗 GNSS 卫星的高度角和方位角。

支持：
  * SP3 精密星历（*.sp3）        -> 拉格朗日插值，GPS/BDS/Galileo/GLONASS 全支持
  * RINEX 2.x / 3.x 广播星历     -> GPS / BDS / Galileo 用开普勒轨道公式
                                   GLONASS 用状态向量 RK4 积分
  * 测站坐标可用 大地坐标(BLH) 或 空间直角坐标(ECEF XYZ)
  * 结果可打印、导出 CSV、画天空图(skyplot)

约定：
  * 方位角 az：从正北起算，顺时针，0~360 度
  * 高度角 el：地平为 0 度，天顶为 90 度
  * 坐标框架：WGS84 / ITRF（SP3 与广播星历都在地固系里，直接相减即可）

常用命令示例（cmd 里，注意路径）：
  python sat_azel.py --demo
  python sat_azel.py --sp3 igs21653.sp3 --site 32.28,118.31,30 --step 300 --out out.csv --plot sky.png
  python sat_azel.py --nav brdc0100.26n --site 32.28,118.31,30 --start "2026-01-10 00:00:00" --end "2026-01-10 06:00:00" --step 600
  python sat_azel.py --nav brdc0100.26n --site 32.28,118.31,30 --prn G01,G02 --cutoff 15 --list
"""

from __future__ import annotations

import argparse
import csv
import glob
import math
import os
import re
import sys
from datetime import datetime, timedelta

# ======================================================================
# 一、常数
# ======================================================================
WGS84_A = 6378137.0                 # 长半轴 (m)
WGS84_F = 1.0 / 298.257223563       # 扁率
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)  # 第一偏心率平方

# 各系统的地心引力常数 GM (m^3/s^2) 与地球自转角速度 (rad/s)
MU = {
    'G': 3.9860050e14,    # GPS    (WGS84)
    'C': 3.986004418e14,  # BDS    (CGCS2000)
    'E': 3.986004418e14,  # Galileo(GTRF)
    'J': 3.986004418e14,  # QZSS
    'R': 3.986004418e14,  # GLONASS(PZ-90)，与 ITRF 有 cm~dm 级差异，此处忽略
    'S': 3.9860050e14,    # SBAS
}
OMGE = {
    'G': 7.2921151467e-5,
    'C': 7.2921150e-5,
    'E': 7.2921151467e-5,
    'J': 7.2921151467e-5,
    'R': 7.2921150e-5,
    'S': 7.2921151467e-5,
}
SEC_PER_WEEK = 604800.0
HALF_WEEK = 302400.0
GLONASS_ACC_SCALE = 1.0  # RINEX 中 GLONASS 加速度单位 km/s^2 -> 转成 m/s^2 在读取时处理


# ======================================================================
# 二、时间与坐标
# ======================================================================
def gpst_seconds(dt: datetime) -> float:
    """UTC(naive datetime) -> GPS 时绝对秒(自 1980-01-06 00:00:00 起，连续不含闰秒)"""
    return (dt - datetime(1980, 1, 6, 0, 0, 0)).total_seconds()


def gpst_ws(dt: datetime):
    """返回 (GPS 周, 周内秒)"""
    s = gpst_seconds(dt)
    w = math.floor(s / SEC_PER_WEEK)
    return int(w), s - w * SEC_PER_WEEK


def datetime_from_gpst(sec: float) -> datetime:
    return datetime(1980, 1, 6, 0, 0, 0) + timedelta(seconds=sec)


def parse_time(text: str) -> datetime:
    """解析 '2026-01-10 00:00:00' / '2026-01-10T00:00:00' / '2026-01-10'"""
    text = text.strip().replace('T', ' ')
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d',
                '%Y/%m/%d %H:%M:%S', '%y-%m-%d %H:%M:%S'):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError('时间格式不对，请用 "2026-01-10 00:00:00" 这种写法：%s' % text)


def blh_to_ecef(lat_deg: float, lon_deg: float, h: float):
    """大地坐标(度, 度, 米) -> ECEF XYZ(米)"""
    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    sp, cp = math.sin(lat), math.cos(lat)
    n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sp * sp)
    x = (n + h) * cp * math.cos(lon)
    y = (n + h) * cp * math.sin(lon)
    z = (n * (1.0 - WGS84_E2) + h) * sp
    return x, y, z


def ecef_to_blh(x: float, y: float, z: float):
    """ECEF XYZ(米) -> 大地坐标(度, 度, 米)，迭代法，几次就收敛"""
    lon = math.atan2(y, x)
    p = math.hypot(x, y)
    lat = math.atan2(z, p * (1.0 - WGS84_E2))
    for _ in range(8):
        sp = math.sin(lat)
        n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sp * sp)
        h = p / math.cos(lat) - n
        new_lat = math.atan2(z, p * (1.0 - WGS84_E2 * n / (n + h)))
        if abs(new_lat - lat) < 1e-14:
            lat = new_lat
            break
        lat = new_lat
    sp = math.sin(lat)
    n = WGS84_A / math.sqrt(1.0 - WGS84_E2 * sp * sp)
    h = (p / math.cos(lat) - n) if abs(math.cos(lat)) > 1e-9 else z / math.sin(lat) - n * (1 - WGS84_E2)
    return math.degrees(lat), math.degrees(lon), h


def ecef_to_azel(site, sat):
    """
    测站 ECEF -> 卫星 ECEF 的站心坐标，返回 (方位角, 高度角, 斜距)，单位：度、度、米
    旋转矩阵 R 把 ECEF 差向量 [dx,dy,dz] 变成 [E, N, U]
    """
    dx = sat[0] - site[0]
    dy = sat[1] - site[1]
    dz = sat[2] - site[2]
    lat, lon, _ = ecef_to_blh(*site)

    sp, cp = math.sin(math.radians(lat)), math.cos(math.radians(lat))
    sl, cl = math.sin(math.radians(lon)), math.cos(math.radians(lon))

    e = -sl * dx + cl * dy
    n = -sp * cl * dx - sp * sl * dy + cp * dz
    u = cp * cl * dx + cp * sl * dy + sp * dz

    dist = math.sqrt(dx * dx + dy * dy + dz * dz)
    horiz = math.hypot(e, n)
    el = math.atan2(u, horiz)
    az = math.atan2(e, n)          # 从北起算，顺时针
    if az < 0:
        az += 2.0 * math.pi
    return math.degrees(az), math.degrees(el), dist


# ======================================================================
# 三、插值
# ======================================================================
def lagrange(xs, ys, x):
    """拉格朗日插值，xs 为自变量列表，ys 为因变量列表（这里逐分量调用）"""
    n = len(xs)
    total = 0.0
    for i in range(n):
        term = ys[i]
        for j in range(n):
            if i != j:
                term *= (x - xs[j]) / (xs[i] - xs[j])
        total += term
    return total


# ======================================================================
# 四、SP3 精密星历
# ======================================================================
class Sp3:
    """读取 SP3 文件，按卫星存放 (时刻, X, Y, Z) 序列"""

    def __init__(self, path: str):
        self.path = path
        self.data = {}          # prn -> list of (mjd_like_seconds, x, y, z)
        self.epochs = []        # 所有历元 datetime（升序、去重）
        self.interval = 900.0   # 默认 15 分钟
        self.order = 9          # 拉格朗日插值阶数
        self._load()

    # ---------- 读取 ----------
    def _load(self):
        with open(self.path, 'r', errors='ignore') as f:
            lines = f.readlines()

        # 头文件里的卫星列表（老格式 SP3 位置行用数字编号时需要）
        sat_list = []
        header_done = False
        for ln in lines:
            if ln.startswith('+'):
                chunk = ln[3:]
                for i in range(0, len(chunk), 3):
                    tok = chunk[i:i + 3].strip()
                    if tok:
                        sat_list.append(tok)
            if ln.startswith('/*') or ln.startswith('*'):
                header_done = True
                break
        # 单位自动判别：先从第一个有效坐标行的量级推断
        unit_scale = None

        cur_epoch = None
        for raw in lines:
            ln = raw.rstrip('\n')
            if not ln:
                continue
            tag = ln[0]
            if tag == '*':
                p = ln.split()
                try:
                    y, mo, d = int(p[1]), int(p[2]), int(p[3])
                    hh, mm = int(p[4]), int(p[5])
                    ss = float(p[6])
                except (IndexError, ValueError):
                    continue
                cur_epoch = datetime(y, mo, d, hh, mm) + timedelta(seconds=ss)
                if not self.epochs or cur_epoch != self.epochs[-1]:
                    self.epochs.append(cur_epoch)
            elif tag in ('P', 'V'):
                if tag == 'V' or cur_epoch is None or len(ln) < 46:
                    continue
                sat_id = ln[1:4].strip()
                if sat_id.isdigit():          # 老格式：用头文件列表映射
                    idx = int(sat_id) - 1
                    if 0 <= idx < len(sat_list):
                        prn = sat_list[idx]
                    else:
                        prn = 'G%02d' % int(sat_id)
                else:
                    prn = sat_id[0].upper() + sat_id[1:]
                try:
                    x = float(ln[4:18])
                    y = float(ln[18:32])
                    z = float(ln[32:46])
                except ValueError:
                    continue
                if abs(x) >= 999999.999000 or abs(y) >= 999999.999000:  # SP3 缺失标记
                    continue
                if unit_scale is None:
                    m = max(abs(x), abs(y), abs(z))
                    if m > 1e8:
                        unit_scale = 1e-3      # 单位是 mm
                    elif m > 1e5:
                        unit_scale = 1.0       # 单位是 m
                    else:
                        unit_scale = 1000.0    # 单位是 km
                k = unit_scale
                self.data.setdefault(prn, []).append((cur_epoch, x * k, y * k, z * k))
            elif tag == 'E' and ln.startswith('EOF'):
                break

        for prn in self.data:
            self.data[prn].sort(key=lambda t: t[0])

        if len(self.epochs) >= 2:
            self.interval = (self.epochs[1] - self.epochs[0]).total_seconds()

    # ---------- 插值 ----------
    def position(self, prn: str, t: datetime, order: int = None):
        """给定时刻内插卫星 ECEF 位置 (m)，超出星历范围返回 None"""
        arr = self.data.get(prn)
        if not arr:
            return None
        if order is None:
            order = self.order
        tsec = [a[0].timestamp() for a in arr]
        tt = t.timestamp()
        if tt < tsec[0] - 1 or tt > tsec[-1] + 1:
            return None
        n = len(arr)
        k = min(order, n)
        if k < 2:
            return arr[0][1], arr[0][2], arr[0][3]

        # 找最近的 k 个历元
        pos = min(range(n), key=lambda i: abs(tsec[i] - tt))
        start = pos - k // 2
        start = max(0, min(start, n - k))
        end = start + k

        xs = tsec[start:end]
        out = []
        for comp in (1, 2, 3):
            ys = [a[comp] for a in arr[start:end]]
            out.append(lagrange(xs, ys, tt))
        return out[0], out[1], out[2]

    def prns(self):
        return sorted(self.data.keys())

    def time_span(self):
        return (self.epochs[0], self.epochs[-1]) if self.epochs else (None, None)


# ======================================================================
# 五、RINEX 广播星历
# ======================================================================
# Fortran 风格的浮点数（允许 D 指数），用它而不是 split()，
# 因为 RINEX 固定宽度格式里相邻两个数字常常粘在一起，例如 "...E+00-0.000000000000E+00"
_FIELD_RE = re.compile(r'[-+]?(?:\d+\.?\d*|\.\d+)[EeDd][-+]?\d+')

# 导航电文里一条记录的第一行。注意"秒"和后面的卫星钟差经常粘在一起
# （例如 "...23 30 00-7.138794753700E-04"），所以必须用正则按结构提，不能用 split
EPOCH_RE = re.compile(r'^\s*([GRECJSI]\d{2})\s+(\d{4})\s+(\d{1,2})\s+(\d{1,2})\s+'
                      r'(\d{1,2})\s+(\d{1,2})\s+(\d{1,2}(?:\.\d+)?)')
# RINEX 2 里卫星号是纯数字，如 " 1 26 01 10 00 00 00.0"
EPOCH_RE2 = re.compile(r'^\s*(\d{1,2})\s+(\d{2})\s+(\d{1,2})\s+(\d{1,2})\s+'
                       r'(\d{1,2})\s+(\d{1,2})\s+(\d{1,2}(?:\.\d+)?)')


def _nums(line: str, n: int):
    """从一行里取前 n 个 Fortran 风格浮点数（D 指数自动转 E），不够就补 0"""
    vals = []
    for m in _FIELD_RE.finditer(line):
        try:
            vals.append(float(m.group().replace('D', 'E').replace('d', 'e')))
        except ValueError:
            continue
        if len(vals) >= n:
            break
    while len(vals) < n:
        vals.append(0.0)
    return vals


def _fix_year(y: int) -> int:
    """RINEX 2 的两位年份补全"""
    if y >= 100:
        return y
    return 1900 + y if y >= 80 else 2000 + y


class RinexNav:
    """读取 RINEX 2/3 导航电文，计算卫星位置"""

    def __init__(self, path: str):
        self.path = path
        self.eph = []           # 每条星历一个 dict
        self.default_sys = self._guess_sys_by_name(path)
        self._load()

    @staticmethod
    def _guess_sys_by_name(path: str) -> str:
        name = os.path.basename(path).lower()
        m = re.search(r'\.\d\d([a-z])(\.rnx)?$', name)
        if m:
            c = m.group(1)
            return {'n': 'G', 'g': 'R', 'l': 'E', 'c': 'C', 'h': 'J', 'b': 'C'}.get(c, 'G')
        if name.endswith('.rnx') or name.endswith('.nav'):
            return 'G'
        return 'G'

    # ---------- 读取 ----------
    def _load(self):
        with open(self.path, 'r', errors='ignore') as f:
            lines = f.readlines()

        # 跳过头段
        i = 0
        while i < len(lines) and 'END OF HEADER' not in lines[i]:
            i += 1
        i += 1

        while i < len(lines):
            ln = lines[i].rstrip('\n')
            if not ln.strip():
                i += 1
                continue
            m = EPOCH_RE.match(ln)
            if m:
                prn = m.group(1)
                sysc = prn[0].upper()
                y = int(m.group(2))
                mo, d, hh, mi = (int(m.group(k)) for k in (3, 4, 5, 6))
                ss = float(m.group(7))
            else:
                m2 = EPOCH_RE2.match(ln)
                if not m2:
                    i += 1
                    continue
                sysc = self.default_sys
                prn = '%s%02d' % (sysc, int(m2.group(1)))
                y = _fix_year(int(m2.group(2)))
                mo, d, hh, mi = (int(m2.group(k)) for k in (3, 4, 5, 6))
                ss = float(m2.group(7))

            toc = datetime(y, mo, d, hh, mi) + timedelta(seconds=ss)
            # GLONASS / SBAS 一条记录 4 行（位置速度加速度按分量分行），其他系统 8 行
            nline = 4 if sysc in ('R', 'S') else 8
            for k in range(1, nline):     # 保险：提前撞上下一条记录就截断
                if i + k < len(lines) and EPOCH_RE.match(lines[i + k]):
                    nline = k
                    break
            block = [lines[i + k].rstrip('\n') if i + k < len(lines) else '' for k in range(1, nline)]

            try:
                if sysc in ('R', 'S'):
                    eph = self._parse_state_vec(prn, sysc, toc, block)
                else:
                    eph = self._parse_kepler(prn, sysc, toc, block)
            except (IndexError, ValueError):
                i += nline
                continue
            if eph:
                eph['clock'] = _nums(ln, 3)
                self.eph.append(eph)
            i += nline

        self.eph.sort(key=lambda e: e['toe_sec'])

    def _parse_kepler(self, prn, sysc, toc, block):
        b = block
        v1 = _nums(b[0], 4)   # IODE, Crs, Delta n, M0
        v2 = _nums(b[1], 4)   # Cuc, e, Cus, sqrtA
        v3 = _nums(b[2], 4)   # Toe, Cic, OMEGA, Cis
        v4 = _nums(b[3], 4)   # i0, Crc, omega, OMEGA DOT
        v5 = _nums(b[4], 4)   # IDOT, Codes, GPS Week, L2P
        if len(v1) < 4 or len(v3) < 4:
            return None
        week = int(v5[2]) if len(v5) > 2 else 0
        toe_sow = v3[0]
        # 把 toe 转成 GPS 时绝对秒（BDS 的周要加上 1356、再加 14 秒系统时差）
        if sysc == 'C':
            toe_sec = (week + 1356) * SEC_PER_WEEK + toe_sow + 14.0
            toe_week = week + 1356
        else:
            toe_sec = week * SEC_PER_WEEK + toe_sow
            toe_week = week
        return {
            'prn': prn, 'sys': sysc,
            'toe_sec': toe_sec, 'toe_sow': toe_sow, 'toe_week': toe_week,
            'toc': toc,
            'crs': v1[1], 'dn': v1[2], 'm0': v1[3],
            'cuc': v2[0], 'e': v2[1], 'cus': v2[2], 'sqrta': v2[3],
            'cic': v3[1], 'omg0': v3[2], 'cis': v3[3],
            'i0': v4[0], 'crc': v4[1], 'omg': v4[2], 'omgd': v4[3],
            'idot': v5[0] if len(v5) > 0 else 0.0,
        }

    def _parse_state_vec(self, prn, sysc, toc, block):
        """
        GLONASS / SBAS 的记录是 4 行，而且是按分量分行的：
            第2行: X(km)   Vx(km/s)   Ax(km/s^2)   健康标志
            第3行: Y(km)   Vy(km/s)   Ay(km/s^2)   频率号(SBAS 为 0)
            第4行: Z(km)   Vz(km/s)   Az(km/s^2)   数据龄期
        """
        b = block
        rx = _nums(b[0], 4)
        ry = _nums(b[1], 4)
        rz = _nums(b[2], 4)
        if abs(rx[0]) + abs(ry[0]) + abs(rz[0]) < 1e3:   # 位置量级明显不对，说明不是这个格式
            return None
        return {
            'prn': prn, 'sys': sysc,
            'toe_sec': gpst_seconds(toc),
            'toe_sow': 0.0, 'toe_week': 0,
            'toc': toc,
            'pos': [rx[0] * 1e3, ry[0] * 1e3, rz[0] * 1e3],
            'vel': [rx[1] * 1e3, ry[1] * 1e3, rz[1] * 1e3],
            'acc': [rx[2] * 1e3, ry[2] * 1e3, rz[2] * 1e3],
        }

    # ---------- 选星历 ----------
    def _pick(self, prn, t):
        best = None
        best_dt = 1e18
        tsec = gpst_seconds(t)
        for e in self.eph:
            if e['prn'] != prn:
                continue
            dt = abs(tsec - e['toe_sec'])
            if dt < best_dt:
                best_dt = dt
                best = e
        return best

    # ---------- 计算位置 ----------
    def position(self, prn: str, t: datetime):
        e = self._pick(prn, t)
        if e is None:
            return None
        if e['sys'] in ('R', 'S'):
            return self._glonass_pos(e, t)
        return self._kepler_pos(e, t)

    @staticmethod
    def _kepler_pos(e, t):
        sysc = e['sys']
        mu = MU.get(sysc, MU['G'])
        omge = OMGE.get(sysc, OMGE['G'])

        a = e['sqrta'] ** 2
        n0 = math.sqrt(mu / (a ** 3))
        tsec = gpst_seconds(t)
        tk = tsec - e['toe_sec']
        # 周跳处理：控制在 ±半周内
        while tk > HALF_WEEK:
            tk -= SEC_PER_WEEK
        while tk < -HALF_WEEK:
            tk += SEC_PER_WEEK

        n = n0 + e['dn']
        mk = e['m0'] + n * tk
        ecc = e['e']

        # 迭代解开普勒方程
        ek = mk
        for _ in range(30):
            ek_new = mk + ecc * math.sin(ek)
            if abs(ek_new - ek) < 1e-13:
                ek = ek_new
                break
            ek = ek_new

        sek, cek = math.sin(ek), math.cos(ek)
        vk = math.atan2(math.sqrt(1.0 - ecc * ecc) * sek, cek - ecc)
        phik = vk + e['omg']

        s2 = math.sin(2.0 * phik)
        c2 = math.cos(2.0 * phik)
        duk = e['cus'] * s2 + e['cuc'] * c2
        drk = e['crs'] * s2 + e['crc'] * c2
        dik = e['cis'] * s2 + e['cic'] * c2

        uk = phik + duk
        rk = a * (1.0 - ecc * cek) + drk
        ik = e['i0'] + dik + e['idot'] * tk

        xp = rk * math.cos(uk)
        yp = rk * math.sin(uk)

        # 升交点经度：注意用周内秒（GPS ICD 中 OMEGA0 是相对本周零点定义的）
        omgk = e['omg0'] + (e['omgd'] - omge) * tk - omge * e['toe_sow']
        so, co = math.sin(omgk), math.cos(omgk)
        si, ci = math.sin(ik), math.cos(ik)

        x = xp * co - yp * ci * so
        y = xp * so + yp * ci * co
        z = yp * si
        return x, y, z

    @staticmethod
    def _glonass_pos(e, t):
        """
        GLONASS：RK4 积分状态向量。电文里给的是地固系(PZ-90)的位置和速度，
        所以运动方程除了中心引力，还要补上自转带来的科里奥利项和离心项
        （J2 项忽略，对高度角的影响在 0.001 度量级）：
            r'' = -mu/r^3 * r - 2*omega x r' - omega x (omega x r) + a_日月
        """
        mu = MU.get(e['sys'], MU['R'])
        om = OMGE.get(e['sys'], OMGE['R'])
        om2 = om * om
        dt = gpst_seconds(t) - e['toe_sec']
        if abs(dt) > 3600:      # 外推超过 1 小时就不算了，误差会明显变大
            return None

        pos = list(e['pos'])
        vel = list(e['vel'])
        acc = list(e['acc'])

        def deriv(p, v):
            r2 = p[0] * p[0] + p[1] * p[1] + p[2] * p[2]
            r = math.sqrt(r2)
            c = -mu / (r2 * r)
            return [v[0], v[1], v[2],
                    (c + om2) * p[0] + 2.0 * om * v[1] + acc[0],
                    (c + om2) * p[1] - 2.0 * om * v[0] + acc[1],
                    c * p[2] + acc[2]]

        nstep = max(1, int(abs(dt) / 30.0) + 1)
        h = dt / nstep
        for _ in range(nstep):
            y0 = pos + vel
            k1 = deriv(y0[0:3], y0[3:6])
            y1 = [y0[i] + 0.5 * h * k1[i] for i in range(6)]
            k2 = deriv(y1[0:3], y1[3:6])
            y2 = [y0[i] + 0.5 * h * k2[i] for i in range(6)]
            k3 = deriv(y2[0:3], y2[3:6])
            y3 = [y0[i] + h * k3[i] for i in range(6)]
            k4 = deriv(y3[0:3], y3[3:6])
            ynew = [y0[i] + h / 6.0 * (k1[i] + 2 * k2[i] + 2 * k3[i] + k4[i]) for i in range(6)]
            pos = ynew[0:3]
            vel = ynew[3:6]
        return pos[0], pos[1], pos[2]

    def prns(self):
        return sorted({e['prn'] for e in self.eph})

    def time_span(self):
        if not self.eph:
            return (None, None)
        tocs = [e['toc'] for e in self.eph]
        return (min(tocs), max(tocs))


# ======================================================================
# 六、演示用的合成星座（自检用，不是真实星历）
# ======================================================================
def make_demo_ephemeris():
    """
    造一组假 GPS 星历，用来验证程序算得对不对。
    数值是编的，卫星位置量级、高度角分布都合理，但别拿去当真数据用。
    """
    nav = RinexNav.__new__(RinexNav)
    nav.path = '<demo>'
    nav.default_sys = 'G'
    nav.eph = []
    base = datetime(2026, 1, 10, 0, 0, 0)
    week, sow = gpst_ws(base)
    a_sqrt = math.sqrt(26560000.0)
    for k in range(8):
        prn = 'G%02d' % (k + 1)
        nav.eph.append({
            'prn': prn, 'sys': 'G',
            'toe_sec': gpst_seconds(base), 'toe_sow': sow, 'toe_week': week,
            'toc': base,
            'crs': 5.0 * (-1) ** k, 'dn': 4.0e-9 * (-1) ** k, 'm0': 0.7 * k,
            'cuc': 1e-6, 'e': 0.008 + 0.001 * k, 'cus': 1e-6, 'sqrta': a_sqrt,
            'cic': 1e-7, 'omg0': math.radians(60.0 * k), 'cis': 1e-7,
            'i0': math.radians(55.0), 'crc': 180.0, 'omg': math.radians(30.0 * k),
            'omgd': -8.0e-9, 'idot': -3.0e-10,
            'clock': [0.0, 0.0, 0.0],
        })
    return nav


# ======================================================================
# 七、主流程
# ======================================================================
def compute_series(provider, site, prns, t0, t1, step, cutoff):
    """算出时间序列，返回 rows 列表"""
    rows = []
    t = t0
    while t <= t1 + timedelta(seconds=1e-6):
        for prn in prns:
            sat = provider.position(prn, t)
            if sat is None:
                continue
            az, el, dist = ecef_to_azel(site, sat)
            if el < cutoff:
                continue
            rows.append({
                'time': t.strftime('%Y-%m-%d %H:%M:%S'),
                'prn': prn,
                'az': round(az, 4),
                'el': round(el, 4),
                'range_km': round(dist / 1000.0, 3),
                'sat_x': round(sat[0], 3),
                'sat_y': round(sat[1], 3),
                'sat_z': round(sat[2], 3),
            })
        t += timedelta(seconds=step)
    return rows


def write_csv(rows, path):
    if not rows:
        return
    with open(path, 'w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def plot_sky(rows, path, title='卫星天空图 (Skyplot)'):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    plt.rcParams['font.sans-serif'] = ['Microsoft YaHei', 'SimHei', 'SimSun', 'DejaVu Sans']
    plt.rcParams['axes.unicode_minus'] = False

    fig = plt.figure(figsize=(7.6, 7.6))
    ax = fig.add_subplot(111, projection='polar')
    ax.set_theta_zero_location('N')     # 0 度（北）放在正上方
    ax.set_theta_direction(-1)          # 顺时针
    ax.set_ylim(0, 90)
    ax.set_yticks([0, 15, 30, 45, 60, 75, 90])
    ax.set_yticklabels(['90°', '75°', '60°', '45°', '30°', '15°', '地平'], fontsize=8)
    ax.set_xticks([math.radians(a) for a in range(0, 360, 45)])
    ax.set_xticklabels(['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'])
    ax.grid(True, alpha=0.35)

    by_prn = {}
    for r in rows:
        by_prn.setdefault(r['prn'], []).append(r)

    def _parse_t(s):
        return datetime.strptime(s, '%Y-%m-%d %H:%M:%S')

    # 估计典型采样间隔，用于判断弧段是否断开
    gaps = []
    for items in by_prn.values():
        ts = [_parse_t(r['time']) for r in items]
        for a, b in zip(ts, ts[1:]):
            g = (b - a).total_seconds()
            if g > 0:
                gaps.append(g)
    gaps.sort()
    seg_thr = (gaps[len(gaps) // 2] * 2.5) if gaps else 2250.0

    cmap = plt.get_cmap('tab20')
    for i, prn in enumerate(sorted(by_prn)):
        items = sorted(by_prn[prn], key=lambda r: r['time'])
        color = cmap(i % 20)
        # 按"连续弧段"分组：时间断开超过阈值就另起一段，
        # 避免把同一颗卫星前后两圈用直线连起来
        segs = []
        cur = [items[0]]
        for prev, it in zip(items, items[1:]):
            gap = (_parse_t(it['time']) - _parse_t(prev['time'])).total_seconds()
            if gap > 0 and gap <= seg_thr:
                cur.append(it)
            else:
                segs.append(cur)
                cur = [it]
        segs.append(cur)
        for seg in segs:
            th = [math.radians(r['az']) for r in seg]
            rr = [90.0 - r['el'] for r in seg]
            if len(seg) > 1:
                ax.plot(th, rr, '-', color=color, linewidth=1.1, alpha=0.7)
            ax.scatter(th, rr, s=8, color=color, label=prn if seg is segs[0] else None, zorder=3)
        # 在最后一个点上标 PRN
        th = math.radians(items[-1]['az'])
        rr = 90.0 - items[-1]['el']
        ax.annotate(prn, (th, rr), fontsize=7, color=color,
                    xytext=(3, 3), textcoords='offset points')

    ax.set_title(title, pad=18)
    ax.legend(loc='upper right', bbox_to_anchor=(1.28, 1.10), fontsize=7, ncol=2)
    fig.tight_layout()
    fig.savefig(path, dpi=150, bbox_inches='tight')
    plt.close(fig)


def autodetect(cwd):
    """在当前目录里找星历文件"""
    for pat in ('*.sp3', '*.SP3', '*.eph', '*.EPH'):
        hits = sorted(glob.glob(os.path.join(cwd, pat)))
        if hits:
            return ('sp3', hits[0])
    for pat in ('*.rnx', '*.RNx', '*.rnx', '*.??n', '*.??N', '*.nav', '*.??g', '*.??l', '*.??c', '*.??p'):
        hits = sorted(glob.glob(os.path.join(cwd, pat)))
        if hits:
            return ('nav', hits[0])
    return (None, None)


def main(argv=None):
    # Windows 控制台编码兜底，避免中文打印炸掉
    try:
        if sys.stdout.encoding and sys.stdout.encoding.lower().replace('-', '') != 'utf8':
            sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

    ap = argparse.ArgumentParser(
        description='GNSS 卫星高度角 / 方位角计算程序',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='例：python sat_azel.py --nav brdc0100.26n --site 32.28,118.31,30 '
               '--start "2026-01-10 00:00:00" --end "2026-01-10 06:00:00" --step 600 --out out.csv --plot sky.png'
    )
    ap.add_argument('--sp3', help='SP3 精密星历文件路径')
    ap.add_argument('--nav', help='RINEX 广播星历文件路径 (*.??n / *.rnx)')
    ap.add_argument('--site', help='测站大地坐标 "纬度,经度,高程(m)"，单位度/度/米')
    ap.add_argument('--site-xyz', help='测站 ECEF 坐标 "X,Y,Z"，单位米（与 --site 二选一）')
    ap.add_argument('--start', help='起始时间 "2026-01-10 00:00:00"')
    ap.add_argument('--end', help='结束时间 "2026-01-10 06:00:00"')
    ap.add_argument('--step', type=float, default=300.0, help='采样间隔，秒（默认 300）')
    ap.add_argument('--single', help='只算这一个时刻，等价于 --start 且 --end 相同')
    ap.add_argument('--prn', help='只算指定卫星，逗号分隔，如 G01,G02')
    ap.add_argument('--sys', help='只算某个系统的卫星，如 G / C,E / G,R,E,C（G=GPS C=BDS E=Galileo R=GLONASS J=QZSS）')
    ap.add_argument('--cutoff', type=float, default=-90.0,
                    help='高度角截止，低于此值不输出（默认 -90，即全部输出）')
    ap.add_argument('--out', help='结果 CSV 输出路径')
    ap.add_argument('--plot', help='天空图输出路径，如 sky.png')
    ap.add_argument('--order', type=int, default=9, help='SP3 拉格朗日插值阶数（默认 9）')
    ap.add_argument('--list', action='store_true', help='只列出星历里有哪些卫星和时段')
    ap.add_argument('--demo', action='store_true', help='用内置合成星历跑一遍演示')
    args = ap.parse_args(argv)

    # ---------- 演示模式 ----------
    if args.demo:
        print('[演示模式] 用的是内置合成星历（编的轨道根数），只用来验证流程是否能跑通。')
        site = blh_to_ecef(32.28, 118.31, 30.0)
        nav = make_demo_ephemeris()
        t0 = datetime(2026, 1, 10, 0, 0, 0)
        t1 = datetime(2026, 1, 10, 12, 0, 0)
        rows = compute_series(nav, site, nav.prns(), t0, t1, 600.0, 0.0)
        here = os.path.dirname(os.path.abspath(__file__))
        out = os.path.join(here, 'demo_azel.csv')
        png = os.path.join(here, 'demo_skyplot.png')
        write_csv(rows, out)
        plot_sky(rows, png, '演示：合成 GPS 星座天空图（滁州 32.28N,118.31E）')
        print('测站 BLH = 32.28, 118.31, 30.0  -> ECEF = %.3f, %.3f, %.3f' % site)
        print('时段 %s ~ %s，步长 600 s，共 %d 条记录' % (t0, t1, len(rows)))
        print('\n前 12 行：')
        print('%-20s %-5s %10s %10s %12s' % ('时间', 'PRN', '方位角°', '高度角°', '斜距km'))
        for r in rows[:12]:
            print('%-20s %-5s %10.3f %10.3f %12.3f' % (r['time'], r['prn'], r['az'], r['el'], r['range_km']))
        print('\n已输出：%s' % out)
        print('已输出：%s' % png)
        return 0

    # ---------- 星历源 ----------
    if args.sp3:
        provider = Sp3(args.sp3)
        kind = 'SP3'
    elif args.nav:
        provider = RinexNav(args.nav)
        kind = '广播星历'
    else:
        k, p = autodetect(os.getcwd())
        if not p:
            print('没找到星历文件。请用 --sp3 或 --nav 指定，或者加 --demo 看演示。')
            return 1
        print('自动找到 %s 星历：%s' % ('SP3' if k == 'sp3' else '广播', p))
        provider = Sp3(p) if k == 'sp3' else RinexNav(p)
        kind = 'SP3' if k == 'sp3' else '广播星历'

    all_prns = provider.prns()
    if not all_prns:
        print('星历里没解析到卫星，检查文件格式是否正确。')
        return 1
    tmin, tmax = provider.time_span()

    if args.list:
        print('%s 文件：%s' % (kind, getattr(provider, 'path', '')))
        print('卫星 (%d 颗)：%s' % (len(all_prns), ', '.join(all_prns)))
        if tmin and tmax:
            print('时间范围：%s ~ %s' % (tmin, tmax))
        return 0

    # ---------- 测站坐标 ----------
    if args.site_xyz:
        site = tuple(float(v) for v in args.site_xyz.split(','))
        lat, lon, hgt = ecef_to_blh(*site)
        print('测站 ECEF = %.3f, %.3f, %.3f  -> BLH = %.6f, %.6f, %.3f' % (site + (lat, lon, hgt)))
    elif args.site:
        lat, lon, hgt = (float(v) for v in args.site.split(','))
        site = blh_to_ecef(lat, lon, hgt)
        print('测站 BLH = %.6f, %.6f, %.3f  -> ECEF = %.3f, %.3f, %.3f' % ((lat, lon, hgt) + site))
    else:
        print('缺测站坐标。用 --site "纬度,经度,高程" 或 --site-xyz "X,Y,Z"。')
        return 1

    # ---------- 时间 ----------
    if args.single:
        t0 = t1 = parse_time(args.single)
    else:
        t0 = parse_time(args.start) if args.start else (tmin or datetime(2026, 1, 1))
        t1 = parse_time(args.end) if args.end else (tmax or t0)
    if t1 < t0:
        t0, t1 = t1, t0

    if args.prn:
        sel = [p.strip().upper() for p in args.prn.split(',')]
    elif args.sys:
        # 兼容 "G,C,E,R" 和 "GCER" 两种写法：按逗号/空白拆开后，再把连写展开成单字母
        toks = [t.strip().upper() for t in args.sys.replace(',', ' ').split()]
        want = [ch for t in toks for ch in t if ch.isalpha()]
        sel = [p for p in all_prns if p[0] in want]
    else:
        sel = all_prns
    prns = [p for p in sel if p in all_prns]
    if not prns:
        print('指定的 PRN 都不在星历里。可用：%s' % ', '.join(all_prns))
        return 1

    if kind == 'SP3':
        provider.order = args.order

    print('计算中：%s ~ %s，步长 %.0f s，%d 颗卫星，截止高度角 %.1f°'
          % (t0, t1, args.step, len(prns), args.cutoff))

    rows = compute_series(provider, site, prns, t0, t1, args.step, args.cutoff)

    if not rows:
        print('没算出结果：可能时段超出星历范围，或截止高度角太高。')
        return 1

    print('\n%-20s %-5s %10s %10s %12s' % ('时间', 'PRN', '方位角°', '高度角°', '斜距km'))
    for r in rows[:20]:
        print('%-20s %-5s %10.3f %10.3f %12.3f' % (r['time'], r['prn'], r['az'], r['el'], r['range_km']))
    if len(rows) > 20:
        print('... 共 %d 条记录' % len(rows))

    if args.out:
        write_csv(rows, args.out)
        print('\nCSV 已保存到：%s' % args.out)
    if args.plot:
        plot_sky(rows, args.plot, '天空图  %s ~ %s' % (t0.strftime('%Y-%m-%d %H:%M'), t1.strftime('%Y-%m-%d %H:%M')))
        print('天空图已保存到：%s' % args.plot)
    return 0


if __name__ == '__main__':
    sys.exit(main())
