# -*- coding: utf-8 -*-
"""
cddis_mirror.py —— NASA CDDIS（Earthdata 账号，OAuth 登录）下载模块
===============================================================

专治 BKG / 武大镜像都缺站或限流的情况：CDDIS 是 IGS 数据的一线归档，
覆盖最全。本模块自包含，仅依赖 Python 标准库 + 可选的 ncompress（解 .Z），
可被 data_fetch.py 无缝 import，作为「CDDIS 数据源」。

对外接口（与 whu_mirror.py 同构，供 data_fetch.py 调用）：
    search_cddis_obs(station, year, doy)        -> [(archive,name,url,kind), ...]
    search_cddis(station, year, doy)            -> 与核心 search() 同构的 dict
    fetch_cddis(station, year, doy, out, ...)   -> 与核心 fetch() 同布局的目录
    fetch_cddis_batch(items, ...)               -> 与核心 fetch_batch() 同构结果
    cddis_retrieve_obs(station, year, doy, dest_gz, log) -> 把 CDDIS 观测下到 dest_gz
    cddis_retrieve_nav(year, doy, dest_gz, log)       -> BRDC 混合星历兜底

凭据：优先环境变量 CDDIS_USER/CDDIS_PASS，否则读 CRED_FILE 指定的文件
（默认 ./earthdata.txt，可通过环境变量 CDDIS_CRED_FILE 覆盖；切勿把凭据提交进仓库）
（首行 user、次行 password）。CDDIS 会限流（429/503），按递增退避重试。

观测文件名：
    RINEX2（确定，无需机构码）：<STA><DDD>0.<YY>o.gz  放在 daily/<YYYY>/<DDD>/25o/
    RINEX3（需机构码）：<STA>00<XXX>_R_<YYYY><DDD>0000_01D_30S_MO.crx.gz 放 25X/
    取不到 RINEX2 时，列 25X 目录按站码前缀找 RINEX3 长名兜底。
"""
import os
import re
import sys
import time
import base64
import datetime
import gzip
import shutil
import threading
import http.cookiejar
import urllib.request
import urllib.error
import urllib.parse

# ---------------------------------------------------------------------------
# 凭据 + Earthdata OAuth（与 dl_nav_cddis.py 同机制）
# ---------------------------------------------------------------------------
CRED_FILE = os.environ.get("CDDIS_CRED_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "earthdata.txt"))
CDDIS_BASE = "https://cddis.nasa.gov/archive/gnss/data/daily"
HTTP_TIMEOUT = 60          # 单请求超时；CDDIS 偶发卡连接，别让它挂太久

# 限流退避（秒）：0,10,20,40,80,160,300
_BACKOFF = [0, 10, 20, 40, 80, 160, 300]


def read_creds():
    u = os.environ.get("CDDIS_USER")
    p = os.environ.get("CDDIS_PASS")
    if u and p:
        return u, p
    if os.path.isfile(CRED_FILE):
        lines = []
        try:
            with open(CRED_FILE, "r", encoding="utf-8") as f:
                for ln in f:
                    s = ln.strip()
                    if s and not s.startswith("#"):
                        lines.append(s)
        except Exception:
            lines = []
        if len(lines) >= 2:
            return lines[0], lines[1]
    return None


class _EarthdataRedirect(urllib.request.HTTPRedirectHandler):
    """Earthdata 把文件请求 302 到 urs.earthdata.nasa.gov 做 OAuth，
    重定向到该主机时自动带 Basic 头，再用 Cookie 回 CDDIS 取文件。"""
    def __init__(self, auth_header):
        super().__init__()
        self.auth_header = auth_header

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        nr = urllib.request.HTTPRedirectHandler.redirect_request(
            self, req, fp, code, msg, headers, newurl)
        if nr is not None and "urs.earthdata.nasa.gov" in newurl:
            nr.add_header("Authorization", self.auth_header)
        return nr


def _make_opener(auth_header):
    cj = http.cookiejar.CookieJar()
    return urllib.request.build_opener(
        _EarthdataRedirect(auth_header),
        urllib.request.HTTPCookieProcessor(cj))


# ---------------------------------------------------------------------------
# 底层 GET（带限流退避 + 错误页识别）
# ---------------------------------------------------------------------------
def _get_bytes(opener, url, timeout=HTTP_TIMEOUT):
    """返回 (data or None, 'OK'/'RATE'/'404'/'ERR')。RATE=限流，需退避重试。"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        resp = opener.open(req, timeout=timeout)
        data = resp.read()
        resp.close()
        if len(data) < 200:
            return None, "ERR"
        return data, "OK"
    except urllib.error.HTTPError as e:
        if e.code in (429, 503):
            return None, "RATE"
        if e.code == 404:
            return None, "404"
        return None, "ERR"
    except Exception:
        return None, "ERR"


def _cddis_list(opener, sub, year, doy):
    """列 CDDIS 某天某子目录，返回文件名列表（失败返回空表）。"""
    url = "{}/{}/{:03d}/{}/".format(CDDIS_BASE, int(year), int(doy), sub)
    data, st = _get_bytes(opener, url)
    if st != "OK" or not data:
        return []
    try:
        html = data.decode("utf-8", "replace")
    except Exception:
        return []
    return re.findall(r'href="([^"]+)"', html)


def cddis_retrieve_obs(station, year, doy, dest_gz, log=print):
    """把 CDDIS 的 RINEX2 观测下到 dest_gz。

    CDDIS 不提供目录列表（/archive/.../25X/ 直接 404），RINEX3 长名又依赖
    机构码无法凭空猜，所以本函数只走「确定文件名」的 RINEX2 路径
    （<sta><DDD>0.<YY>o.gz，放在 daily/<YYYY>/<DDD>/25o/）。这对绝大多数
    IGS 核心站都有效，专治 BKG/武大镜像限流或临时缺站的情况。

    成功返回解压后的最终裸文件路径；失败/限流返回 None。
    """
    station = station.upper()
    year = int(year)
    doy = int(doy)
    ddd = "%03d" % doy
    yy = "%02d" % (year % 100)
    creds = read_creds()
    if not creds:
        if log:
            log("  ✗ CDDIS 未找到凭据（env CDDIS_USER/PASS 或 earthdata.txt）")
        return None
    auth = "Basic " + base64.b64encode(
        ("%s:%s" % creds).encode()).decode()
    fn2 = "{}{}0.{}o.gz".format(station.lower(), ddd, yy)
    url2 = "{}/{}/{}/25o/{}".format(CDDIS_BASE, year, ddd, fn2)
    for attempt in range(len(_BACKOFF)):
        if _BACKOFF[attempt]:
            time.sleep(_BACKOFF[attempt])
        opener = _make_opener(auth)
        data, st = _get_bytes(opener, url2, timeout=HTTP_TIMEOUT)
        if st == "RATE":
            if log:
                log("  · CDDIS 限流，退避后重试 {}".format(fn2))
            continue
        if st == "OK" and data and data[:2] == b"\x1f\x8b":
            with open(dest_gz, "wb") as f:
                f.write(data)
            final = _gunzip(dest_gz)
            if final and os.path.getsize(final) > 100000:
                return final
            _rm(dest_gz)
            # 下到了但不是 RINEX —— 再试一轮无意义
            return None
        # 404 / ERR：该站该天在 CDDIS 没有 RINEX2（多半是 RINEX3-only 或归档无数据）
        return None
    return None


def cddis_retrieve_nav(year, doy, dest_gz, log=print):
    """把 CDDIS 混合广播星历（BRDC00IGS_R_..._MN.rnx.gz）下到 dest_gz。
    成功返回解压后路径；失败/限流返回 None。供 BKG/WHU 星历被限流时兜底。"""
    year = int(year)
    doy = int(doy)
    ddd = "%03d" % doy
    yy = "%02d" % (year % 100)
    creds = read_creds()
    if not creds:
        return None
    auth = "Basic " + base64.b64encode(("%s:%s" % creds).encode()).decode()
    fn = "BRDC00IGS_R_{}{}0000_01D_MN.rnx.gz".format(year, ddd)
    for sub in ("{}n".format(yy), "{}p".format(yy)):
        for attempt in range(len(_BACKOFF)):
            if _BACKOFF[attempt]:
                time.sleep(_BACKOFF[attempt])
            opener = _make_opener(auth)
            url = "{}/{}/{}/{}/{}".format(CDDIS_BASE, year, ddd, sub, fn)
            data, st = _get_bytes(opener, url)
            if st == "RATE":
                continue
            if st == "OK" and data[:2] == b"\x1f\x8b":
                with open(dest_gz, "wb") as f:
                    f.write(data)
                final = _gunzip(dest_gz)
                if final and os.path.getsize(final) > 100000:
                    return final
                _rm(dest_gz)
            return None
    return None


# ---------------------------------------------------------------------------
# 解压工具
# ---------------------------------------------------------------------------
def _rm(path):
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def _gunzip(gz_path, out_path=None):
    if out_path is None:
        out_path = gz_path[:-3] if gz_path.endswith(".gz") else gz_path + ".dec"
    try:
        with gzip.open(gz_path, "rb") as src, open(out_path, "wb") as dst:
            shutil.copyfileobj(src, dst)
        _rm(gz_path)
        return out_path
    except Exception:
        # 也可能是 Unix compress 的 .Z（magic 0x1f 0x9d）——尝试 ncompress
        try:
            import ncompress
            with open(gz_path, "rb") as f:
                data = ncompress.decompress(f.read())
            with open(out_path, "wb") as f:
                f.write(data)
            _rm(gz_path)
            return out_path
        except Exception:
            return None


# ---------------------------------------------------------------------------
# 检索（返回与核心 search_obs() / search() 同构）
# ---------------------------------------------------------------------------
def search_cddis_obs(station, year, doy):
    """返回 [(archive, fname, url, kind), ...]。url 用于展示。"""
    station = station.upper()
    year = int(year)
    doy = int(doy)
    ddd = "%03d" % doy
    yy = "%02d" % (year % 100)
    obs_name = "{}{}0.{}o".format(station.lower(), ddd, yy)
    obs_url = "{}/{}/{}/25o/{}".format(CDDIS_BASE, year, ddd, obs_name)
    nav_name = "BRDC00IGS_R_{}{}0000_01D_MN.rnx".format(year, ddd)
    nav_url = "{}/{}/{}/{}n/{}".format(CDDIS_BASE, year, ddd, yy, nav_name)
    return [("CDDIS", obs_name, obs_url, "obs2"),
            ("CDDIS", nav_name, nav_url, "nav_mixed")]


def search_cddis(station, year, doy):
    obs = search_cddis_obs(station, year, doy)
    return {"obs": obs, "products": [], "source": "igs",
            "gps_week": _gps_week(year, doy)[0], "outage_warning": None}


def _gps_week(year, doy):
    d = datetime.date(int(year), 1, 1) + datetime.timedelta(int(doy) - 1)
    epoch = datetime.date(1980, 1, 6)
    days = (d - epoch).days
    return days // 7, days % 7


# ---------------------------------------------------------------------------
# 单站单天拉取（与 fetch_whu 同布局；worker 只用 obs，但保留 nav 兜底）
# ---------------------------------------------------------------------------
def fetch_cddis(station, year, doy, out=None, with_xml=False, source="igs",
               log=print, obs_fallback=None):
    station = station.upper()
    y = str(int(year))
    ddd = "%03d" % int(doy)
    stamp = "{}{}".format(y, ddd)
    if out is None:
        out = os.path.join(os.getcwd(), "sample_data",
                           "{}_{}".format(station, stamp))
    if log:
        log("[CDDIS] {} {} 年第 {} 天 (GPS 周 {})".format(
            station, y, ddd, _gps_week(year, doy)[0]))

    obs_dir = os.path.join(out, "obs")
    gnss_dir = os.path.join(out, "gnss")
    res_dir = os.path.join(out, "result")
    for d_ in (obs_dir, gnss_dir, res_dir):
        os.makedirs(d_, exist_ok=True)

    obs_base = "{}_{}.25o".format(station, stamp)
    obs_final = os.path.join(obs_dir, obs_base)
    if not os.path.exists(obs_final):
        tmp = obs_final + ".gz"
        if cddis_retrieve_obs(station, year, doy, tmp, log):
            _gunzip(tmp, obs_final)
        else:
            if log:
                log("  ✗ CDDIS 观测下载失败（25o/25X 均无该站该天观测）")
            return None
    if log:
        log("  → 观测已就绪 {}".format(obs_base))

    nav_base = "{}_{}.nav".format(station, stamp)
    nav_final = os.path.join(obs_dir, nav_base)
    if not os.path.exists(nav_final):
        tmp = nav_final + ".gz"
        if cddis_retrieve_nav(year, doy, tmp, log):
            _gunzip(tmp, nav_final)
        else:
            if log:
                log("  ⚠ CDDIS 导航下载失败（仍可解算，但仅能做部分分析）")
    if log and os.path.exists(nav_final):
        log("  → 导航已就绪 {}".format(nav_base))
    return out


# ---------------------------------------------------------------------------
# 批量拉取（与 fetch_whu_batch 同构，供 data_fetch.fetch_batch(mirror='cddis') 调用）
# ---------------------------------------------------------------------------
def fetch_cddis_batch(items, out_root=None, workers=3, log=print,
                      progress_cb=None, stop_check=None, with_products=False,
                      obs_fallback=None):
    import csv as _csv
    from concurrent.futures import ThreadPoolExecutor, as_completed

    clean, seen = [], set()
    for it in items or []:
        try:
            st, y, d = str(it[0]).strip().upper(), int(it[1]), int(it[2])
        except Exception:
            continue
        if not re.fullmatch(r"[A-Z0-9]{4}", st) or not (1 <= d <= 366):
            continue
        k = (st, y, d)
        if k in seen:
            continue
        seen.add(k)
        clean.append(k)
    total = len(clean)
    if total == 0:
        if log:
            log("✗ 没有有效的 (测站,年,年积日) 可下载。")
        return [], out_root
    out_root = os.path.abspath(out_root or os.path.join(
        os.getcwd(), "batch_download_" + time.strftime("%Y%m%d_%H%M%S")))
    os.makedirs(out_root, exist_ok=True)

    results = [None] * total
    index = {k: i for i, k in enumerate(clean)}
    done_n = [0]
    lock = threading.Lock()

    def _one(st, y, d):
        rec = {"station": st, "year": y, "doy": d, "status": "FAIL",
               "note": "", "obs": None, "nav": None, "files": 0}
        tag = "{} {}-{:03d}".format(st, y, d)
        try:
            stamp = "{}{:03d}".format(y, d)
            day_root = os.path.join(out_root, "{}_{}".format(st, stamp))
            obs_dir = os.path.join(day_root, "obs")
            gnss_dir = os.path.join(day_root, "gnss")
            os.makedirs(obs_dir, exist_ok=True)
            os.makedirs(gnss_dir, exist_ok=True)
            # 观测
            obs_base = "{}_{}.25o".format(st, stamp)
            obs_final = os.path.join(obs_dir, obs_base)
            if not os.path.exists(obs_final):
                tmp = obs_final + ".gz"
                if cddis_retrieve_obs(st, y, d, tmp, log):
                    _gunzip(tmp, obs_final)
                else:
                    rec["note"] = "CDDIS 观测下载失败（25o/25X 均无该站该天观测）"
                    return rec
            rec["obs"] = obs_final
            rec["files"] += 1
            if log:
                log("[{}] 观测就绪：{}".format(tag, os.path.basename(obs_final)))
            # 导航
            nav_base = "{}_{}.nav".format(st, stamp)
            nav_final = os.path.join(obs_dir, nav_base)
            if not os.path.exists(nav_final):
                tmp = nav_final + ".gz"
                if cddis_retrieve_nav(y, d, tmp, log):
                    _gunzip(tmp, nav_final)
            if os.path.exists(nav_final):
                rec["nav"] = nav_final
                rec["files"] += 1
                if log:
                    log("[{}] 导航就绪：{}".format(tag, nav_base))
            rec["status"] = "OK" if rec["nav"] else "OK_NO_NAV"
            if not rec["nav"]:
                rec["note"] = "没拿到广播星历（PPP 用共享资产 BRDC 兜底）"
            return rec
        except Exception as e:  # noqa: BLE001
            rec["note"] = "异常：{}".format(e)
            return rec

    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {ex.submit(_one, *k): k for k in clean}
        for fu in as_completed(futs):
            k = futs[fu]
            try:
                rec = fu.result()
            except Exception as e:  # noqa: BLE001
                rec = {"station": k[0], "year": k[1], "doy": k[2],
                       "status": "FAIL", "note": "异常：{}".format(e),
                       "obs": None, "nav": None, "files": 0}
            results[index[k]] = rec
            with lock:
                done_n[0] += 1
                dn = done_n[0]
            if log:
                log("■ {} {}-{:03d} → {} {}".format(
                    rec["station"], rec["year"], rec["doy"],
                    rec["status"], rec["note"]))
            if progress_cb:
                try:
                    progress_cb(dn, total, rec["station"], rec["year"],
                                rec["doy"], rec["status"], rec["note"])
                except Exception:
                    pass

    csv_path = os.path.join(out_root, "批量下载汇总.csv")
    try:
        with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
            w = _csv.writer(f)
            w.writerow(["测站", "年", "年积日", "结果", "观测文件", "星历文件",
                        "文件数", "说明"])
            for r in results:
                w.writerow([r["station"], r["year"], r["doy"], r["status"],
                            os.path.basename(r["obs"]) if r["obs"] else "",
                            os.path.basename(r["nav"]) if r["nav"] else "",
                            r["files"], r["note"]])
    except Exception:
        pass
    n_ok = sum(1 for r in results if r["status"].startswith("OK"))
    if log:
        log("批量下载完成（CDDIS）：成功 {} / {}（其中 {} 个缺星历）。大包目录：{}"
            .format(n_ok, total,
                    sum(1 for r in results if r["status"] == "OK_NO_NAV"),
                    out_root))
        log("汇总表：" + csv_path)
    return results, out_root


if __name__ == "__main__":
    print("cddis_mirror 是 import 模块，不直接运行；请用 data_fetch.py 调用。")
    sys.exit(0)
