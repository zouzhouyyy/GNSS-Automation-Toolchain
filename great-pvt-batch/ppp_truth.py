# -*- coding: utf-8 -*-
"""
ppp_truth.py  ——  站坐标真值的下载、归算与外符合比对

数据源（2026-09-08 调研确认可白名单访问）：
  1) IGS 框架坐标（IGS 站 + mm 级 + 含速度）：
       https://files.igs.org/pub/station/coord/IGb20/IGb20.ssc  (1.3MB, 343 站)
       参考历元 2015:001, 需用速度归算到观测日
  2) EUREF/EPN 日解 SINEX（EPN 站 + 当天历元）：
       https://igs.bkg.bund.de/root_ftp/EUREF/products/<GPS周>/EUR0OPSSNX_<YYYY><DDD>0000_01D_01D_SOL.SNX.gz
       参考历元就是当天，不用归算；394 站
  3) 单 AC 解（BKG/NKG/ROB/GFZ…）作备选，AAER 不在任何 EPN 解中

AAER 是法国 IGN-RGP 私站，不在 EPN 也不在 IGb20，仍只能走内符合+重复性。
"""

import os
import re
import gzip
import json
import datetime
import urllib.request
import ssl

# —— 路径常量 ——
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "truth_cache")
os.makedirs(CACHE_DIR, exist_ok=True)

IGb20_SSC_URL = "https://files.igs.org/pub/station/coord/IGb20/IGb20.ssc"
IGb20_LOCAL = os.path.join(CACHE_DIR, "IGb20.ssc")
IGb20_PARSED = os.path.join(CACHE_DIR, "igb20_parsed.json")

BKG = "https://igs.bkg.bund.de/root_ftp"
EUR_SNX_DIR = BKG + "/EUREF/products/{wk}/EUR0OPSSNX_{y}{d:03d}0000_01D_01D_SOL.SNX.gz"
EUR_SNX_LOCAL_TPL = os.path.join(CACHE_DIR, "EUR0OPSSNX_{y}{d:03d}.snx.gz")
EUR_PARSED_TPL = os.path.join(CACHE_DIR, "EUR0OPSSNX_{y}{d:03d}.json")


def _ssl_ctx():
    """BKG / files.igs.org 的证书握手偶尔有问题，这里放宽一下。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _http(url, timeout=300, dest=None, retries=3):
    """下载到 bytes 或到 dest 路径。Windows urllib 偶尔 IncompleteRead，
    这里带 Range 续传 + 重试。"""
    if dest is None:
        last_err = None
        for _ in range(retries):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                return urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()).read()
            except Exception as e:
                last_err = e
        raise last_err
    # 写入文件：先看已有字节数
    pos = os.path.getsize(dest) if os.path.isfile(dest) else 0
    if pos:
        print(f"  续传（已下 {pos//1024} KB）...", flush=True)
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            if pos:
                req.add_header("Range", f"bytes={pos}-")
            resp = urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx())
            # 【踩过的坑】BKG 服务器**不认 Range**：发了 Range 它照样回 200 整段。
            # 这时候再按 "ab" 追加，等于把完整内容接到上次那个半截文件后面，
            # 文件必然损坏（症状是 gzip 报 "Compressed file ended before the
            # end-of-stream marker"）。所以只有真正拿到 206 才敢续传。
            code = getattr(resp, "status", None) or resp.getcode()
            if pos and code != 206:
                print("  服务器不支持断点续传（回 %s），从头重下" % code, flush=True)
                pos = 0
            mode = "ab" if pos else "wb"
            with open(dest, mode) as f:
                while True:
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    pos += len(chunk)
            return  # 整段下完
        except Exception as e:
            print(f"  第 {attempt+1} 次下载失败：{e}（已累计 {os.path.getsize(dest) if os.path.isfile(dest) else 0} 字节）", flush=True)
            pos = os.path.getsize(dest) if os.path.isfile(dest) else 0
    raise RuntimeError(f"下载失败：{url}")


def gps_week(year, doy):
    d0 = datetime.date(1980, 1, 6)
    d = datetime.date(year, 1, 1) + datetime.timedelta(days=doy - 1)
    return (d - d0).days // 7


def doy_to_date(year, doy):
    return datetime.date(year, 1, 1) + datetime.timedelta(days=doy - 1)


# ======================== IGb20 解析 ========================

NUM = r"[-+]?\d*\.?\d+[EeDd][-+]?\d+"
PAT_STA = re.compile(
    rf"^\s+\d+\s+(STAX|STAY|STAZ)\s+(\S+)\s+A\s+\d+\s+\S+\s+m\s+\d+\s+({NUM})\s+({NUM})", re.M
)
PAT_VEL = re.compile(
    rf"^\s+\d+\s+(VELX|VELY|VELZ)\s+(\S+)\s+A\s+\d+\s+\S+\s+m/y\s+\d+\s+({NUM})\s+({NUM})", re.M
)


def fetch_igb20(force=False):
    """下载并解析 IGb20 SSC（343 站，含 ITRF2020 坐标+速度）。返回 {station: {x,y,z,vx,vy,vz,ref_epoch}}。"""
    if not force and os.path.isfile(IGb20_PARSED):
        return json.load(open(IGb20_PARSED, encoding="utf-8"))
    if force or not os.path.isfile(IGb20_LOCAL):
        print("下载 IGb20.ssc ...", flush=True)
        with open(IGb20_LOCAL, "wb") as f:
            f.write(_http(IGb20_SSC_URL, 180))
    print("解析 IGb20.ssc ...", flush=True)
    txt = open(IGb20_LOCAL, encoding="latin-1", errors="ignore").read()
    d = {}
    for typ, code, val, std in PAT_STA.findall(txt):
        code = code.strip()
        d.setdefault(code, {})[typ] = (float(val.replace("D", "E").replace("d", "e")),
                                        float(std.replace("D", "E").replace("d", "e")))
    for typ, code, val, std in PAT_VEL.findall(txt):
        code = code.strip()
        d.setdefault(code, {})[typ] = (float(val.replace("D", "E").replace("d", "e")),
                                        float(std.replace("D", "E").replace("d", "e")))
    # 参考历元 (IGS 2 位年 + DOY，比如 15:001:00000 = 2015 年第 1 天)
    m = re.search(r"STAX\s+\S+\s+A\s+\d+\s+(\d+):(\d+):\d+", txt)
    if m:
        ref = (2000 + int(m.group(1)), int(m.group(2)))
    else:
        # 退路：4 位年份
        m2 = re.search(r"STAX\s+\S+\s+A\s+\d+\s+(\d{4}):(\d+)", txt)
        ref = (int(m2.group(1)), int(m2.group(2))) if m2 else (2015, 1)
    for code, v in d.items():
        v["ref_epoch"] = ref
        v["frame"] = "IGS20/ITRF2020"
    json.dump(d, open(IGb20_PARSED, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return d


def get_igb20_truth(station, year, doy):
    """返回观测日当天的 ITRF XYZ 坐标（已用速度归算）。找不到返回 None。"""
    d = fetch_igb20()
    rec = d.get(station.upper())
    if not rec or "STAX" not in rec:
        return None
    # 归算：xyz(t) = xyz(t0) + vel * (year_dec - ref_year_dec)
    ref_y, ref_d = rec["ref_epoch"]
    t0 = doy_to_date(ref_y, ref_d)
    t1 = doy_to_date(year, doy)
    dt_year = (t1 - t0).days / 365.25
    out = {}
    for axis, vel_key in (("STAX", "VELX"), ("STAY", "VELY"), ("STAZ", "VELZ")):
        x0, _ = rec[axis]
        v, _ = rec.get(vel_key, (0.0, 0.0))
        out[axis[-1].lower()] = x0 + v * dt_year  # m
    out["frame"] = rec["frame"]
    out["source"] = "IGb20.ssc"
    return out


# ======================== EUR0OPSSNX 解析 ========================

PAT_EUR_EST = re.compile(
    rf"^\s+\d+\s+(STAX|STAY|STAZ)\s+(\S+)\s+A\s+\d+\s+\S+\s+m\s+\d+\s+({NUM})\s+({NUM})", re.M
)


def _gzip_ok(path):
    """gzip 文件能不能从头读到尾。下载被截断时会抛 EOFError / BadGzipFile。"""
    try:
        with gzip.open(path, "rb") as f:
            while f.read(1 << 20):
                pass
        return True
    except Exception:
        return False


def fetch_euref_snx(year, doy, force=False):
    """下载并解析 EUR0OPSSNX 日解 SINEX（394 站）。返回 {station: {x,y,z,sx,sy,sz}}。"""
    local = EUR_SNX_LOCAL_TPL.format(y=year, d=doy)
    parsed = EUR_PARSED_TPL.format(y=year, d=doy)
    if not force and os.path.isfile(parsed):
        return json.load(open(parsed, encoding="utf-8"))
    need = force or not os.path.isfile(local) or os.path.getsize(local) < 100000
    # 上次下了一半的坏文件不能当成有效缓存，否则会一直卡在"解析失败"上
    if not need and not _gzip_ok(local):
        print("  本地 %s 是截断的坏文件，删掉重下" % os.path.basename(local), flush=True)
        os.remove(local)
        need = True
    if need:
        url = EUR_SNX_DIR.format(wk=gps_week(year, doy), y=year, d=doy)
        print("下载", url, "...", flush=True)
        _http(url, 300, dest=local, retries=5)
    print("解析", os.path.basename(local), "...", flush=True)
    txt = gzip.open(local, "rt", encoding="latin-1", errors="ignore").read()
    d = {}
    for typ, code, val, std in PAT_EUR_EST.findall(txt):
        code = code.strip()
        v = float(val.replace("D", "E").replace("d", "e"))
        s = float(std.replace("D", "E").replace("d", "e"))
        d.setdefault(code, {})[typ[-1].lower()] = (v, s)
    # 只保留 XYZ 三轴齐全的
    d = {k: v for k, v in d.items() if len(v) == 3}
    json.dump(d, open(parsed, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return d


def get_euref_truth(station, year, doy):
    """返回 EUR0OPSSNX 当天的 ITRF XYZ 坐标（参考历元就是当天）。找不到返回 None。

    关于框架：SINEX 头里**没有**声明框架（+FILE/REFERENCE 段是空的），早期注释
    里写的 "ETRS89" 只是猜的，别照抄进论文。实测能反证它不是 ETRS89/ETRF：
    ETRF2014 与 ITRF 在 2025 年相差约 0.3~0.4 m（欧亚板块 2010 年起的漂移），
    而拿这份坐标当基准时，GREAT-PVT（ITRF/IGS20 历元解）与 RTKLIB 的水平偏差
    都 < 1 cm。所以它就是**观测历元的 ITRF/IGS 一致坐标**，量纲和我们的解对得上。
    """
    d = fetch_euref_snx(year, doy)
    rec = d.get(station.upper())
    if not rec:
        return None
    out = {k: v[0] for k, v in rec.items()}
    out["frame"] = "EPN日解(ITRF一致,历元=当天)"
    out["source"] = f"EUR0OPSSNX_{year}{doy:03d}.SNX"
    return out


# ======================== 统一入口 ========================

def get_truth(station, year, doy):
    """
    拿一个站某天的真值坐标。优先 EPN 日解（当天），找不到退到 IGb20（要归算），
    都找不到返回 None。
    """
    try:
        t = get_euref_truth(station, year, doy)
        if t:
            return t
    except Exception as e:
        print(f"  EUR0OPSSNX 失败 ({e})，退到 IGb20", flush=True)
    try:
        t = get_igb20_truth(station, year, doy)
        if t:
            return t
    except Exception as e:
        print(f"  IGb20 失败 ({e})", flush=True)
    return None


def list_available_igb20():
    """返回 IGb20 已收录的站名列表。"""
    return sorted(fetch_igb20().keys())


if __name__ == "__main__":
    # 冒烟测试
    print("== IGb20 ==")
    d = fetch_igb20()
    print("总站数:", len(d), "| BJFS:", "BJFS" in d, "| GODN:", "GODN" in d, "| AAER:", "AAER" in d, "| HARB:", "HARB" in d)
    for s in ["BJFS", "GODN"]:
        t = get_igb20_truth(s, 2025, 80)
        if t:
            print(f"  {s} 2025-080: X={t['x']:.3f} Y={t['y']:.3f} Z={t['z']:.3f}  ({t['frame']})")
    print("== EUR0OPSSNX ==")
    d = fetch_euref_snx(2025, 80)
    print("总站数:", len(d), "| 含 AAER:", "AAER" in d, "| 含 HARB:", "HARB" in d)
    for s in ["AAER", "HARB", "BJFS", "GODN"]:
        t = get_euref_truth(s, 2025, 80)
        if t:
            print(f"  {s} 2025-080: X={t['x']:.3f} Y={t['y']:.3f} Z={t['z']:.3f}  ({t['frame']})")
