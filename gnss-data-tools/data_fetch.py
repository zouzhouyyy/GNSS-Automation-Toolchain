# -*- coding: utf-8 -*-
r"""
GREAT-PVT 数据获取助手
======================
解决「找 GNSS 数据慢、易踩坑」的老大难问题。两条路径都覆盖：

【1) 网上检索（web retrieval）】
    给定「测站 + 年 + 年积日」，自动到 BKG 镜像的两个观测归档
    （IGS / EUREF）和 IGS 周产品目录去"看一眼"有哪些文件可用，
    把结果整理成一张清单返回。这一步全是程序对数据中心的 HTTP 查询，
    也就是"从网上检索"。

    检索曾经是全流程最慢的一环（一次 14~36 秒），现已做四级加速：
      ① 文件名模板 + HEAD 直探（0.2 秒，常用站还带种子模板）
      ② keep-alive 连接池，省掉重复 TLS 握手
      ③ 目录页本地缓存（老日期永久；一天目录对所有站通用）
      ④ 三个目录并发 + 停机扫描按天并发
    实测单站单天提速 13.5 倍、停机扫描提速 74~89 倍，结果与旧版逐条一致。

【2) 程序自己调用（programmatic fetch）】
    同一个接口，自动把 RINEX 观测 / 混合导航 / IGS 最终精密产品
    （SP3 + CLK）下载下来，做 Hatanaka 解压、按 GREAT 期望的文件名
    归一化，并整理成
        sample_data/STATION_YYYYDDD/{obs, gnss, model, result}
    结构，还能顺手生成一份可直接 `GREAT_PVT.exe -x` 的 xml 配置。
    这就是"程序自己调用"把数据准备好。

为什么需要它：
    上次手动找数据踩了一堆坑——翻 BKG 目录、猜文件名、下错 GPS 周、
    Hatanaka 解压、产品路径大小写全来一遍。这个模块把这些都封装掉，
    让"拿到数据"从几十分钟变成一条命令 / 一个按钮。

数据来源说明：
    * 观测 / 导航：BKG 镜像（igs.bkg.bund.de），无需登录。
    * 精密产品分三个源（--products 选）：
        igs —— IGS 组合最终产品 IGS0OPSFIN，纯 GPS。只能做 GPS-only 浮点解
               （卫星约 10 颗，固定率恒 0）。
        cod —— CODE 多系统最终产品 COD0OPSFIN（GPS+GAL+GLO，82 颗星）+ CODE
               的 OSB 相位偏差。能自动生成"多系统固定解"xml，实测固定率约
               三成、卫星约 17 颗（AAER 2025080）。这是 BKG 上能自动拿到的
               最好组合。
        wum —— 不用网络，直接在本地归档目录里找 WUM0MGXFIN 那套 MGEX 最终
               产品（SP3+CLK+OSB），生成四系统固定解 xml，实测固定率约 98%、
               卫星约 25 颗。本地没有就自动退回 cod。
      BKG 上**没有** WUM0MGXFIN（whu.cn 也连不通），所以"下载 + 自动配对"能
      拿到的上限就是 cod 那三成；要 98% 必须自备 WUM 产品。

命令行用法：
    python 数据获取助手.py week   --year 2025 --doy 081
    python 数据获取助手.py search --station AAER --year 2025 --doy 081
    python 数据获取助手.py fetch  --station AAER --year 2025 --doy 081 \
                                  --out ./data_out --products cod
"""

import os
import re
import sys
import ssl
import time
import json
import gzip
import http.client
import threading
import urllib.request
import urllib.error
import datetime

# ---------------------------------------------------------------------------
# 基础常量
# ---------------------------------------------------------------------------
BKG = "https://igs.bkg.bund.de/root_ftp"
# 观测归档：同一个测站可能只在其中一个里，所以两个都查
OBS_ARCHIVES = [
    ("IGS",   f"{BKG}/IGS/obs"),
    ("EUREF", f"{BKG}/EUREF/obs"),
]
PRODUCT_BASE = f"{BKG}/IGS/products"   # 后面拼 /<GPS周>/
# 各分析中心（AC）贡献的产品放在 IGSac 下，和 IGS 组合产品同一套周目录结构。
# 实测（2026-09-21）：
#   IGS/products/  → 只有 IGS0OPSFIN（纯 GPS 的 IGS 组合解）
#   IGSac/products/→ 有 COD0OPS{FIN,RAP,ULT}、WHU0OPS{RAP,ULT}、GFZ/ESA/EMR/USN、
#                    以及 IGS2/IGS3OPSRTS（IGS 实时组合的 OSB 偏差）
# 注意：WHU0OPSRAP 实测只含 GPS+GLO（不是全系统），WUM0MGXFIN 这个"真·多系统 MGEX
# 最终解"并不在 BKG 上（whu.cn 目前连不通），所以 BKG 能拿到的最好组合是 COD。
PRODUCT_BASE_MULTI = f"{BKG}/IGSac/products"

# Hatanaka 解压失败时回退调用的 Python（workbuddy 隔离 venv，已装 hatanaka）
WB_VENV_PY = os.path.join(
    os.path.expanduser("~"),
    ".workbuddy", "binaries", "python", "envs", "default", "Scripts", "python.exe")

# 站点停机档案缓存（json）。CLI outage --scan 会刷新它，
# search() 检索失败时会自动调 get_outage_warning() 看是不是在停机段中。
OUTAGE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "station_outages.json")

# BKG 上全部活跃站名清单（由 _fetch_station_list.py 抓取生成）
STATION_LIST_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "stations_list.json")

HTTP_TIMEOUT = 40

# 单个文件分几段并行下载（BKG 支持 Range，多线程能明显提速）。
# 设为 1 就退化成原来的单线程，出问题可以随时降回来。
DL_THREADS = 8
# 同时最多开几条 TCP 连接（几个文件并行 × 每文件线程数），别把服务器打挂
MAX_CONNS = 16
# 小于这个体积的文件不值得开多段（开线程的开销反而超过收益），走单线程
DL_MIN_SPLIT = 256 * 1024

# ---- 检索提速相关 ---------------------------------------------------------
# 心得（实测）：BKG 上一个观测日目录页有 200~250 KB，拉一次要 3~13 秒，
# 而且响应延迟抖动极大（服务器握手 + 生成目录，不是带宽瓶颈）。
# 所以提速的关键不是"下得更快"，而是"少发请求、少拉字节"：
#   1) keep-alive：同一线程复用 TLS 连接，省掉每次握手（0.7~2 s/次）
#   2) 文件名模板：记住上次的完整文件名，下次只换日期后用 HEAD 直探
#      （HEAD 只要 0.2~0.9 s，比拉整页目录快 10~40 倍）
#   3) 目录页本地缓存：历史日期不会再变，缓存后重复检索几乎零延迟
#   4) 并发：观测两个归档 + 产品目录同时查，总耗时取"最慢的一路"而不是求和
SEARCH_WORKERS = 8          # 检索最大并发数（同时最多几个 HTTP 请求）
DIR_CACHE_TTL = 6 * 3600    # 近几天的目录缓存 6 小时后失效
DIR_STABLE_DAYS = 3         # 距今 3 天以上的目录视作不会再变，永久缓存
PATTERN_TTL_DAYS = 45       # 文件名模板超过 45 天没验证过，就再列一次目录刷新
CACHE_MAX_MB = 200          # 目录缓存磁盘占用上限，超了按最旧优先淘汰

def _software_root():
    """GREAT-PVT软件 根目录（源码/GUI启动器 的上两级）"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

CACHE_ROOT = os.path.join(_software_root(), ".cache", "retrieval")
PATTERN_FILE = os.path.join(CACHE_ROOT, "name_patterns.json")
DIR_CACHE_DIR = os.path.join(CACHE_ROOT, "dirlists")
_WRITE_TICKS = 0            # 写了多少张目录页（每 10 张查一次磁盘占用）

# 种子模板：常用站的文件名（2025 DOY081/150 实测抓到）。obs 都是真实存在的文件名；
# nav 只给「归档里确有该站混合导航」的站（AAER→EUREF、HARB→IGS）——其余站（GODN/
# WUHN/BJFS/SHAO）在 IGS obs 日归档里只有观测、没有按站分的导航文件，硬塞 nav 只会
# 多发几次必然 404 的 HEAD，所以不写。写进来就能让这些站「第一次也走 HEAD」，
# 省掉首次那次 ~20 秒的目录列举。万一哪天站方改了接收机编号 / 机构码，HEAD 会 404
# 并自动退回列目录，安全。
# 注意：BJFS、SHAO 是 RINEX2 短名（bjfs0810.25x / shao0810.25x），其余是 RINEX3 长名。
_SEED_PATTERNS = {
    "AAER": {"EUREF": {
        "src_year": 2025, "src_doy": 81,
        "kinds": {
            "obs3": ["AAER00FRA_R_20250810000_01D_30S_MO.crx.gz"],
            "nav_mixed": ["AAER00FRA_R_20250810000_01D_MN.rnx.gz"],
        }}},
    "BJFS": {"IGS": {
        "src_year": 2025, "src_doy": 81,
        "kinds": {"obs2": ["bjfs0810.25d.gz"]}}},
    "GODN": {"IGS": {
        "src_year": 2025, "src_doy": 81,
        "kinds": {"obs3": ["GODN00USA_R_20250810000_01D_30S_MO.crx.gz"]}}},
    "HARB": {"IGS": {
        "src_year": 2025, "src_doy": 81,
        "kinds": {
            "obs3": ["HARB00ZAF_R_20250810000_01D_30S_MO.crx.gz"],
            "nav_mixed": ["HARB00ZAF_R_20250810000_01D_MN.rnx.gz"],
        }}},
    "WUHN": {"IGS": {
        "src_year": 2025, "src_doy": 81,
        "kinds": {"obs3": ["WUHN00CHN_R_20250810000_01D_30S_MO.crx.gz"]}}},
    "SHAO": {"IGS": {
        "src_year": 2025, "src_doy": 81,
        "kinds": {"obs2": ["shao0810.25d.gz"]}}},
}


# ---------------------------------------------------------------------------
# 时间换算
# ---------------------------------------------------------------------------
def doy_to_date(year, doy):
    """年积日 -> 日期"""
    return datetime.date(year, 1, 1) + datetime.timedelta(days=int(doy) - 1)


def gps_week(year, doy):
    """返回 (GPS周, 周内天)。GPS 纪元 1980-01-06 是周日（周内天 0）。"""
    d = doy_to_date(int(year), int(doy))
    epoch = datetime.date(1980, 1, 6)
    days = (d - epoch).days
    return days // 7, days % 7


# ---------------------------------------------------------------------------
# 底层 HTTP 辅助（keep-alive 连接池 + 目录缓存）
# ---------------------------------------------------------------------------
class _HttpPool:
    """每线程复用一条 HTTPS 长连接。

    为什么要它：BKG 建一次 TLS 握手要 0.7~2 秒，而检索时我们会连着发好几个
    请求（两个归档目录 + 若干 HEAD 探测）。复用连接就是把这部分开销一次性
    摊掉。服务器偶尔会单方面掐断连接（RemoteDisconnected），所以每次请求
    失败就地重连重试，上层无感。
    """
    _REDIRECT = (301, 302, 303, 307, 308)

    def __init__(self, host="igs.bkg.bund.de", port=443, timeout=HTTP_TIMEOUT):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._tls = threading.local()

    def _conn(self):
        c = getattr(self._tls, "conn", None)
        if c is None:
            c = http.client.HTTPSConnection(
                self.host, self.port,
                context=ssl.create_default_context(), timeout=self.timeout)
            self._tls.conn = c
        return c

    def _reset(self):
        c = getattr(self._tls, "conn", None)
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
        self._tls.conn = None

    @staticmethod
    def _path_of(url):
        m = re.match(r"^https?://[^/]+(.*)$", url)
        return (m.group(1) or "/") if m else url

    def request(self, method, url, headers=None, retries=2, follow=3):
        """发一个请求，返回 (status, headers小写dict, body bytes)。"""
        path = self._path_of(url)
        hdr = dict(UA)
        if headers:
            hdr.update(headers)
        last = None
        for attempt in range(retries + 1):
            try:
                conn = self._conn()
                conn.request(method, path, headers=hdr)
                r = conn.getresponse()
                body = r.read()
                status = r.status
                hdrs = {k.lower(): v for k, v in r.getheaders()}
                # 服务器偶发掐断 follow-up，重连重放
                if status in self._REDIRECT and follow > 0:
                    loc = hdrs.get("location")
                    if loc:
                        if loc.startswith("/"):
                            loc = f"https://{self.host}{loc}"
                        return self.request("GET", loc, headers, retries, follow - 1)
                return status, hdrs, body
            except Exception as e:
                last = e
                self._reset()
                time.sleep(0.15 * (attempt + 1))
        raise IOError(f"HTTP {method} {url} 失败：{last}")

    def head_ok(self, url, retries=1):
        """HEAD 探测文件是否存在。返回 Content-Length（存在）或 0（不存在）。"""
        try:
            status, hdrs, _ = self.request("HEAD", url, None, retries)
        except Exception:
            return 0
        if status in (200, 203, 206):
            try:
                return int(hdrs.get("content-length") or 0)
            except ValueError:
                return 1
        return 0

    def close_idle(self):
        self._reset()


_POOL = _HttpPool()


def _http_get_text(url):
    _, _, raw = _POOL.request("GET", url)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="replace")


def _http_get_bytes(url):
    _, _, raw = _POOL.request("GET", url)
    return raw


def _http_exists(url):
    return _POOL.head_ok(url) > 0


# ---- 目录页本地缓存（老数据不会变，缓存后重复检索零延迟）----------------
def _dir_cache_path(url):
    import hashlib
    h = hashlib.sha1(url.encode("utf-8")).hexdigest()
    return os.path.join(DIR_CACHE_DIR, h[:2], h + ".txt")


def _dir_is_stable(url):
    """目录对应的观测日距今 >= DIR_STABLE_DAYS 天 -> 内容不会再变"""
    m = re.search(r"/(\d{4})/(\d{3})/?$", url)
    if not m:
        return False
    try:
        d = doy_to_date(int(m.group(1)), int(m.group(2)))
    except Exception:
        return False
    return (datetime.date.today() - d).days >= DIR_STABLE_DAYS


def _list_hrefs(url, ttl=DIR_CACHE_TTL):
    """取目录页里所有 <a href="..."> 的链接名。先查本地缓存，再去 HTTP。"""
    cache = _dir_cache_path(url)
    stable = _dir_is_stable(url)
    if os.path.isfile(cache):
        age = time.time() - os.path.getmtime(cache)
        if stable or age < ttl:
            try:
                with open(cache, "r", encoding="utf-8") as f:
                    txt = f.read()
                # 只有真的有内容才算命中：万一上次写入被中断留下半截文件，
                # 直接返回空会让检索误判成「这天没数据」
                if txt.strip():
                    return txt.splitlines()
            except Exception:
                pass
    hrefs = []
    try:
        html = _http_get_text(url)
        hrefs = [h for h in re.findall(r'href="([^"]+)"', html) if h]
    except Exception:
        hrefs = []
    if hrefs:
        try:
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            with open(cache, "w", encoding="utf-8") as f:
                f.write("\n".join(hrefs))
            _maybe_trim_cache()
        except Exception:
            pass
    return hrefs


def _maybe_trim_cache(max_mb=CACHE_MAX_MB):
    """每写 10 张目录页查一次总大小，超上限就按最旧优先淘汰。

    一张目录页约 250 KB，扫一年会有 700 多张，不清理能滚到近 200 MB。
    只淘汰目录缓存，文件名模板（小得多且更值钱）不动。
    """
    global _WRITE_TICKS
    _WRITE_TICKS += 1
    if _WRITE_TICKS % 10:
        return
    try:
        if not os.path.isdir(DIR_CACHE_DIR):
            return
        limit = max_mb * 1024 * 1024
        files = []
        for root, _, fs in os.walk(DIR_CACHE_DIR):
            for f in fs:
                p = os.path.join(root, f)
                try:
                    files.append((os.path.getmtime(p), os.path.getsize(p), p))
                except OSError:
                    pass
        total = sum(s for _, s, _ in files)
        if total <= limit:
            return
        files.sort(key=lambda x: x[0])          # 最旧的先走
        for _, s, p in files:
            if total <= limit:
                break
            try:
                os.remove(p)
                total -= s
            except OSError:
                pass
    except Exception:
        pass


def _cache_fresh(url):
    """这张目录页本地还新吗？（老日期永久有效，近期按 TTL）"""
    cache = _dir_cache_path(url)
    if not os.path.isfile(cache):
        return False
    if _dir_is_stable(url):
        return True
    return (time.time() - os.path.getmtime(cache)) < DIR_CACHE_TTL


def clear_cache():
    """清空目录缓存（诊断用：怀疑缓存脏了就调它）"""
    import shutil
    n = 0
    if os.path.isdir(DIR_CACHE_DIR):
        for root, _, files in os.walk(DIR_CACHE_DIR):
            n += len(files)
        shutil.rmtree(DIR_CACHE_DIR, ignore_errors=True)
    return n


# ---------------------------------------------------------------------------
# 文件名模板：把上次查到的文件名存下来，下次换个日期直接套
#   例：AAER00FRA_R_20250810000_01D_30S_MO.crx.gz
#       -> AAER00FRA_R_20250820000_01D_30S_MO.crx.gz
#   这类名字里的机构码（FRA/USA…）没法凭空猜，所以第一次照样要列目录，
#   但记住之后，同站其它日期就只要一次 HEAD（0.2 秒）就能确认有没有。
# ---------------------------------------------------------------------------
_PAT_LOCK = threading.Lock()
_PAT_CACHE = {"t": 0.0, "d": None}   # 模板档案的内存快照（见 _load_patterns）
_LAST_TOUCH = [0.0]           # _touch_pattern 的落盘节流水位（60 秒一次）
_WARM_LOCK = threading.Lock()
_WARM_BUSY = set()            # 正在后台预热的 URL，防止重复请求


def _load_patterns():
    """读模板档案。并发场景（停机扫描会几十次调用）走 5 秒内的内存快照，
    省掉重复磁盘 IO；写操作会同步刷新快照，不担心读到旧数据。"""
    if _PAT_CACHE["d"] is not None and time.time() - _PAT_CACHE["t"] < 5:
        return _PAT_CACHE["d"]
    data = {}
    if os.path.isfile(PATTERN_FILE):
        try:
            with open(PATTERN_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                data = raw.get("stations", {}) or {}
        except Exception:
            data = {}
    elif not os.path.isdir(os.path.dirname(PATTERN_FILE)):
        data = {}
    _PAT_CACHE["t"] = time.time()
    _PAT_CACHE["d"] = data
    return data


def _save_patterns(data):
    _PAT_CACHE["t"] = time.time()
    _PAT_CACHE["d"] = data
    try:
        os.makedirs(os.path.dirname(PATTERN_FILE), exist_ok=True)
        with open(PATTERN_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "stations": data}, f,
                      ensure_ascii=False, indent=1)
    except Exception:
        pass


def _apply_template(name, src_year, src_doy, year, doy):
    """把文件名里的日期换成目标日期"""
    sy, sd, ty, td = int(src_year), int(src_doy), int(year), int(doy)
    full = f"{sy}{sd:03d}"
    if full in name:                       # RINEX3 长名：YYYY + DDD 连着写
        return name.replace(full, f"{ty}{td:03d}")
    out = name
    if f"{sd:03d}" in out:                 # RINEX2 短名：站名后面跟 DDD
        out = out.replace(f"{sd:03d}", f"{td:03d}")
    ys, yd = f"{sy % 100:02d}", f"{ty % 100:02d}"
    if f".{ys}" in out:                    # RINEX2 短名：扩展名里的两位年
        out = out.replace(f".{ys}", f".{yd}")
    return out


def _record_pattern(station, archive, year, doy, results):
    """把这次列目录挑出来的文件名记进本地档案，供以后 HEAD 直探使用"""
    """
    把这次列目录挑出来的文件名记进本地档案，供以后 HEAD 直探使用。

    这里是**整体覆盖**而不是追加：每个归档只存一份源日期（src_year/src_doy），
    如果只往里堆名字，旧名字就会带着错误的源日期被拿去拼 URL——既拼出一堆
    重复候选多发几次 HEAD，还可能命错文件。所以以最新一次真实目录为准。
    """
    if not results:
        return
    st = station.upper()
    with _PAT_LOCK:
        data = _load_patterns()
        rec = data.setdefault(st, {}).setdefault(archive, {})
        kinds = {}
        for _arch, name, _url, kind in results:
            lst = kinds.setdefault(kind, [])
            if len(lst) < 3:               # 一种类型最多留 3 个候选
                lst.append(name)
        rec["kinds"] = kinds
        rec["src_year"] = int(year)
        rec["src_doy"] = int(doy)
        rec["updated"] = time.strftime("%Y-%m-%d")
        rec["verified"] = rec["updated"]      # 刚从真实目录核实过，重置过期计时
        _save_patterns(data)


def warm_up(year, doy, workers=SEARCH_WORKERS):
    """后台预热：提前把某天的目录页拉进本地缓存。

    一次粗粒度的问题在于「第一次查某天要等 20~30 秒」。目录页对所有测站
    通用，所以在用户敲日期的时候就在后台把它拉下来，等人真正点检索时，
    走的已经是本地缓存。幂等：已经新鲜的目录会跳过，异常一律静默。
    返回这次真正下载了几张目录页。
    """
    from concurrent.futures import ThreadPoolExecutor
    y = str(int(year))
    ddd = f"{int(doy):03d}"
    week, _ = gps_week(year, doy)
    urls = [f"{base}/{y}/{ddd}/" for _a, base in OBS_ARCHIVES]
    urls.append(f"{PRODUCT_BASE}/{week}/")
    with _WARM_LOCK:
        urls = [u for u in urls
                if not _cache_fresh(u) and u not in _WARM_BUSY]
        _WARM_BUSY.update(urls)          # 已经在拉的就不重复开线程
    if not urls:
        return 0
    done = 0
    try:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(urls)))) as ex:
            for r in ex.map(lambda u: len(_list_hrefs(u)), urls):
                done += 1 if r else 0
    finally:
        with _WARM_LOCK:
            _WARM_BUSY.difference_update(urls)
    return done


def _touch_pattern(patterns_st, archives):
    """标记模板今天验证过（用于 PATTERN_TTL_DAYS 过期判断）。

    停机扫描并发时会几十次地命中同一个站的模板，每次都读改写整个 json 太浪费，
    所以按 60 秒节流：这期间重复调用只记时间戳，不落盘。
    """
    ts = time.strftime("%Y-%m-%d")
    if not archives or time.time() - _LAST_TOUCH[0] < 60:
        return
    _LAST_TOUCH[0] = time.time()
    with _PAT_LOCK:
        data = _load_patterns()
        for a in set(archives):
            if a in data.get(patterns_st, {}):
                data[patterns_st][a]["verified"] = ts
        _save_patterns(data)


def _templates_stale(station):
    """模板是不是太久没拿到真实目录里校核过了？过期就走一次目录刷新。

    这么做的理由：模板只记「上次命中的那个归档」。万一某站后来在另一个归档
    也开始上传数据，模板会一直漏报。所以每隔 PATTERN_TTL_DAYS 天，宁可慢
    一次（约 20 秒）也要重新校核一遍，保证和旧版列目录的口径一致。
    """
    rec = _load_patterns().get(station.upper(), {})
    if not rec:
        return True
    today = datetime.date.today()
    for r in rec.values():
        v = r.get("verified") or r.get("updated")
        try:
            d = datetime.datetime.strptime(v, "%Y-%m-%d").date()
        except Exception:
            return True
        if (today - d).days < PATTERN_TTL_DAYS:
            return False            # 只要有一个归档还新鲜就够用
    return True


def _pattern_candidates(station, year, doy):
    """按模板拼出候选 URL。返回 [(archive, name, url, kind), ...]"""
    st = station.upper()
    y = str(int(year))
    ddd = f"{int(doy):03d}"
    rec = _load_patterns().get(st, {})
    cands = []
    seen = set()
    for archive, base in OBS_ARCHIVES:
        r = rec.get(archive)
        if not r:
            continue
        sy, sd = r.get("src_year"), r.get("src_doy")
        if sy is None or sd is None:
            continue
        url_dir = f"{base}/{y}/{ddd}/"
        for kind, names in (r.get("kinds") or {}).items():
            for nm in names:
                guess = _apply_template(nm, sy, sd, y, ddd)
                # 不同源日期的名字可能换算成同一个目标名，去重省掉多余 HEAD
                key = (archive, guess)
                if key in seen:
                    continue
                seen.add(key)
                cands.append((archive, guess, url_dir + guess, kind))
    return cands


def _parallel_head(cands, workers=SEARCH_WORKERS):
    """并发 HEAD 探测。返回命中的 [(archive, name, url, kind), ...]

    候选项往往只有「观测 + 导航」两个，这时不另起线程池——在当前线程顺序执行
    反而更快：既能复用本线程那条 keep-alive 连接省掉握手（0.5~1 秒），也省了
    开线程的调度开销。候选多了再上线程池。
    """
    from concurrent.futures import ThreadPoolExecutor
    if not cands:
        return []
    if len(cands) <= 2:
        hits = [c for c in cands if _POOL.head_ok(c[2])]
    else:
        def probe(c):
            return c if _POOL.head_ok(c[2]) else None

        hits = []
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(cands)))) as ex:
            for r in ex.map(probe, cands):
                if r:
                    hits.append(r)
    # 观测优先排前面，导航排后面（和列目录时的返回习惯一致）
    order = {"obs3": 0, "obs2": 1, "nav_mixed": 2, "nav_gps": 3}
    hits.sort(key=lambda h: order.get(h[3], 9))
    return hits


def _search_one_archive(archive, base, st, y, ddd):
    """在一个归档的某天目录里挑出和该站相关的文件（列目录兜底用）"""
    url_dir = f"{base}/{y}/{ddd}/"
    hits = []
    for href in _list_hrefs(url_dir):
        name = href.rstrip("/")
        # 先用 str 子串快速过滤，再上正则（目录里上千条，省掉大部分正则开销）
        if st not in name.upper():
            continue
        if not re.search(st, name, re.IGNORECASE):
            continue
        kind = classify_file(name)
        if kind is None:
            continue
        hits.append((archive, name, f"{url_dir}{name}", kind))
    return hits


# ---------------------------------------------------------------------------
# 【检索】网上检索可用数据
# ---------------------------------------------------------------------------
def classify_file(fname):
    """判断 BKG 文件名属于哪一类，返回 kind 或 None"""
    low = fname.lower()
    if re.search(r"_mo\.crx\.gz$", low) or re.search(r"_mo\.rnx\.gz$", low):
        return "obs3"          # RINEX 3 观测（Hatanaka 压缩）
    if re.search(r"_mo_\d", low):
        return "obs3"
    # RINEX 2 观测：4 小写字母 + 3 位 doy + 0 + .YY[od](.gz)
    #   裸数据  .YYo  （如 bjfs0100.25o）
    #   压缩后  .YYd.gz （Hatanaka，如 bjfs0100.25d.gz）
    #   * 结尾可能是 d(压缩) 或 o(原始)，且可能带 .gz
    if re.match(r"^[a-z]{4}\d{3}0\.\d{2}[od](\.gz)?$", low):
        return "obs2"
    if re.search(r"_mn\.rnx\.gz$", low) or re.search(r"_mn\.rnx$", low):
        return "nav_mixed"     # 混合多系统导航
    # RINEX 2 GPS 广播导航：ssssddd0.YY[nng](.gz)
    if re.match(r"^[a-z]{4}\d{3}[0-9a-z]?\.\d{2}[nng](\.gz)?$", low):
        return "nav_gps"
    return None


def _brdc_nav_hit(year, doy):
    """归档检索没给出广播星历时的兜底：BKG 标准 BRDC 路径 IGS/BRDC/YYYY/DDD/。

    混合星历是"按天"的（不按测站），有些测站目录下检索不到，
    但 IGS/BRDC 下一定有（2020 年以前的老日期可能没有这种命名，探测不到就返回 None）。
    """
    y = str(int(year))
    ddd = f"{int(doy):03d}"
    yy = f"{int(year) % 100:02d}"
    for fn in (f"BRDC00IGS_R_{y}{ddd}0000_01D_MN.rnx.gz",   # 新命名（约 2021 起）
               f"brdc{ddd}0.{yy}n.Z",                        # 老命名（Unix compress）
               f"brdc{ddd}0.{yy}n.gz"):
        url = f"{BKG}/IGS/BRDC/{y}/{ddd}/{fn}"
        ok, total = _probe_range(url)
        if ok and total > 0:
            return ("IGS-BRDC", fn, url, "nav_mixed")
    return None


def _ensure_nav(hits, year, doy):
    """星历优选/兜底：BKG 标准 BRDC（IGS 组合广播星历）最规范。

    有些测站自带的 RINEX3 混合星历（…_MN.rnx）格式比较野——实测 NOT1 站
    2023-213 那份文件的 BDSA 电离层行一大堆，Anubis 2.3.0 读到就直接崩
    （退出码 0xC0000409 / 3221226505）。能拿到 BRDC 就优先用它；
    拿不到（2020 年以前 BKG 常没有这种命名）再保留原来的星历。
    """
    try:
        nav = _brdc_nav_hit(year, doy)
    except Exception:
        nav = None
    if not nav:
        return hits
    rest = [h for h in hits if h[3] not in ("nav_mixed", "nav_gps")]
    return [nav] + rest


def search_obs(station, year, doy, use_pattern=True, mirror="bkg"):
    """
    检索某测站在 IGS / EUREF 两个归档中某天的可用文件。
    返回 [(archive, fname, url, kind), ...]

    三级提速策略（都不改变返回结果）：
      1. 有文件名模板且未过期 -> 并发 HEAD 直探（~0.2 秒/个，拿不到再往下）
      2. 无模板 / 模板超过 PATTERN_TTL_DAYS 天没校核 -> 并发列 IGS + EUREF 目录
      3. 目录页本身走本地缓存：老日期的目录不会再变，第二次起几乎零延迟

    mirror="whu" 时改走武汉大学 IGS 数据中心（国内镜像，绕开 BKG 限流）。
    """
    if mirror == "whu":
        m = _load_whu_mirror()
        if m:
            return m.search_whu_obs(station, year, doy)
    from concurrent.futures import ThreadPoolExecutor
    y = str(int(year))
    ddd = f"{int(doy):03d}"
    st = station.upper()

    # ---- 1) 模板优先：HEAD 直探（任何一步出问题都安全退回列目录）----
    if use_pattern and not _templates_stale(st):
        try:
            hits = _parallel_head(_pattern_candidates(st, year, doy))
        except Exception:
            hits = []
        if hits:
            _touch_pattern(st, [h[0] for h in hits])
            return _ensure_nav(hits, year, doy)

    # ---- 2) 兜底：两个归档同时列目录（原来是串行 2 次，现在聚合为 1 次最慢）
    results = []
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = [ex.submit(_search_one_archive, a, b, st, y, ddd)
                for a, b in OBS_ARCHIVES]
        for fu in futs:
            try:
                results.extend(fu.result())
            except Exception:
                pass

    # ---- 3) 记下文件名模板，下次同站直接 HEAD ----
    for a, _b in OBS_ARCHIVES:
        got = [r for r in results if r[0] == a]
        if got:
            _record_pattern(st, a, year, doy, got)
    return _ensure_nav(results, year, doy)


def product_spec(year, doy, source="igs"):
    """把「产品源」翻译成 (周目录, {种类: 文件名模板})。

    source:
      * "igs" —— IGS 组合最终产品 IGS0OPSFIN，纯 GPS。只能做 GPS-only 浮点解
        （卫星 ~10 颗，固定率恒 0%，因为没 Galileo、也没相位偏差）。
      * "cod" —— CODE 多系统最终产品 COD0OPS{FIN}（GPS+GAL+GLO，实测 82 颗星），
        再配 CODE 的 OSB 相位偏差做固定解。这是 BKG 上能自动拿到的最好的
        多系统组合（AAER 2025080 实测固定率 33.3%，卫星 16.8 颗）。
    """
    week, _ = gps_week(year, doy)
    stamp = f"{int(year)}{int(doy):03d}0000"
    if source == "cod":
        return (f"{PRODUCT_BASE_MULTI}/{week}/", {
            "SP3": f"COD0OPSFIN_{stamp}_01D_05M_ORB.SP3.gz",
            "CLK": f"COD0OPSFIN_{stamp}_01D_30S_CLK.CLK.gz",
            "BIA": f"COD0OPSRAP_{stamp}_01D_01D_OSB.BIA.gz",
        })
    return (f"{PRODUCT_BASE}/{week}/", {
        "SP3": f"IGS0OPSFIN_{stamp}_01D_15M_ORB.SP3.gz",
        "CLK": f"IGS0OPSFIN_{stamp}_01D_30S_CLK.CLK.gz",
    })


def wum_archive_dirs(year, doy, extra=None):
    """WUM MGEX 最终产品可能在的本地目录（BKG 上没有，只能自己攒）。

    约定几个常见位置：
      <软件根>/归档数据/mgex_products/<YYYYDDD>/
      <软件根>/归档数据/<YYYYDDD>_PPP_AR/products/
      <软件根>/sample_data/<YYYYDDD>_PPP_AR/products/
      <out 的同级>/mgex_products/<YYYYDDD>/
    extra 可以再补一个目录。
    """
    root = _software_root()
    stamp = f"{int(year)}{int(doy):03d}"
    cands = [
        os.path.join(root, "归档数据", "mgex_products", stamp),
        os.path.join(root, "归档数据", f"{stamp}_PPP_AR", "products"),
        os.path.join(root, "sample_data", f"{stamp}_PPP_AR", "products"),
        os.path.join(root, "归档数据", "products", stamp),
    ]
    if extra:
        cands.insert(0, extra)
    return [d for d in cands if os.path.isdir(d)]


def find_local_wum(year, doy, extra=None):
    """在本地找 WUM0MGXFIN 那套 MGEX 最终产品。找到就返回
    {"SP3": 路径, "CLK": 路径, "BIA": 路径}；缺任何一个都返回 None。
    """
    stamp = f"{int(year)}{int(doy):03d}0000"
    want = {
        "SP3": f"WUM0MGXFIN_{stamp}_01D_05M_ORB.SP3",
        "CLK": f"WUM0MGXFIN_{stamp}_01D_30S_CLK.CLK",
        "BIA": f"WUM0MGXFIN_{stamp}_01D_01D_OSB.BIA",
    }
    found = {}
    for d in wum_archive_dirs(year, doy, extra):
        for kind, name in want.items():
            if kind in found:
                continue
            p = os.path.join(d, name)
            if os.path.isfile(p):
                found[kind] = p
        if len(found) == 3:
            break
    return found if len(found) == 3 else None


def search_products(year, doy, source="igs"):
    """检索某天对应的精密产品。返回 [(kind, fname, url), ...]

    产品文件名是固定格式（<AC>0OPS<LVL>_YYYYDDD0000_01D_...），不必列整页
    目录，直接 HEAD 探几个名字就行；探不到再回退列目录（老周次的 RAP 产品
    会被清掉，只有 FIN 常驻，所以回退分支是必需的）。
    """
    from concurrent.futures import ThreadPoolExecutor
    url_dir, wanted = product_spec(year, doy, source)
    cands = [(k, f, url_dir + f) for k, f in wanted.items()]
    found = {}
    with ThreadPoolExecutor(max_workers=len(cands)) as ex:
        futs = {ex.submit(_POOL.head_ok, url): (k, f, url) for k, f, url in cands}
        for fu, meta in futs.items():
            try:
                if fu.result():
                    found[meta[0]] = (meta[0], meta[1], meta[2])
            except Exception:
                pass

    if len(found) < len(wanted):
        hrefs = _list_hrefs(url_dir)
        hrefs = {h.rstrip("/") for h in hrefs}
        for k, fname in wanted.items():
            if k not in found and fname in hrefs:
                found[k] = (k, fname, url_dir + fname)
    return [found[k] for k in ("SP3", "CLK", "BIA") if k in found]


def _load_whu_mirror():
    """懒加载武大镜像模块（whu_mirror.py）。找不到返回 None，调用方回退 BKG。

    这个模块是用 spec_from_file_location 动态加载的，Python 不会把它的目录
    自动塞进 sys.path，所以"直接 import whu_mirror"在 GUI 场景下大概率失败。
    这里做两级兜底：先按普通 import 试，再按本文件同级目录按路径加载。
    """
    try:
        import whu_mirror
        return whu_mirror
    except Exception:
        pass
    try:
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        cand = os.path.join(here, "whu_mirror.py")
        if not os.path.isfile(cand):
            return None
        spec = importlib.util.spec_from_file_location("whu_mirror", cand)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["whu_mirror"] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def _load_cddis_mirror():
    """懒加载 CDDIS 镜像模块（cddis_mirror.py），与 _load_whu_mirror 同机制。

    找不到返回 None，调用方回退 BKG。用 spec_from_file_location 按路径加载，
    避免 GUI 场景下「直接 import cddis_mirror」因 sys.path 不含本目录而失败。
    """
    try:
        import cddis_mirror
        return cddis_mirror
    except Exception:
        pass
    try:
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        cand = os.path.join(here, "cddis_mirror.py")
        if not os.path.isfile(cand):
            return None
        spec = importlib.util.spec_from_file_location("cddis_mirror", cand)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["cddis_mirror"] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def search(station, year, doy, source="igs", mirror="bkg"):
    """检索入口：观测 + 产品，返回结构化 dict（方便 GUI / CLI 展示）

    观测检索和产品检索互不依赖，所以放进线程池并行 —— 总耗时取较慢的那一
    路，而不是两者相加。source 见 product_spec()。
    mirror="whu" 时改走武汉大学 IGS 数据中心（国内镜像，绕开 BKG 限流）。
    """
    if mirror == "whu":
        m = _load_whu_mirror()
        if m:
            return m.search_whu(station, year, doy)
        # 模块缺失则回退 BKG（继续下面逻辑）
    if mirror == "cddis":
        m = _load_cddis_mirror()
        if m:
            return m.search_cddis(station, year, doy)
        # 模块缺失则回退 BKG（继续下面逻辑）
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_obs = ex.submit(search_obs, station, year, doy)
        f_prod = ex.submit(search_products, year, doy, source)
        obs = f_obs.result()
        prod = f_prod.result()
    warning = get_outage_warning(station, year, doy) if not obs else None
    return {"obs": obs, "products": prod, "source": source,
            "gps_week": gps_week(year, doy)[0],
            "outage_warning": warning}


# ---------------------------------------------------------------------------
# 站点停机档案
# ---------------------------------------------------------------------------
def load_outages():
    """读取站点停机档案 JSON；文件不存在/坏掉则返回空档案"""
    if not os.path.isfile(OUTAGE_FILE):
        return {"version": 1, "scanned_through": "", "stations": {}}
    try:
        with open(OUTAGE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("version", 1)
        data.setdefault("stations", {})
        data.setdefault("scanned_through", "")
        return data
    except Exception:
        return {"version": 1, "scanned_through": "", "stations": {}}


def save_outages(data):
    """写回站点停机档案"""
    os.makedirs(os.path.dirname(OUTAGE_FILE), exist_ok=True)
    with open(OUTAGE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_stations_list():
    """
    读取 BKG 全站名清单，并返回"哪些站已经建了停机档案"。
    返回 (all_stations, archived_set)
      - all_stations: 已建档站排前面，其余按字母排；清单缺失时退化为仅已建档站
      - archived_set: 已在 station_outages.json 里的站名集合
    """
    archived = set(load_outages().get("stations", {}).keys())
    allst = []
    if os.path.isfile(STATION_LIST_FILE):
        try:
            with open(STATION_LIST_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            raw = data.get("stations", [])
            if isinstance(raw, list):
                allst = sorted({str(s).strip().upper() for s in raw if str(s).strip()})
        except Exception:
            allst = []
    # 已建档的排最前面，方便直接选
    rest = [s for s in allst if s not in archived]
    ordered = sorted(archived) + rest
    # 清单缺失时至少把已建档的给出，别让下拉框空掉
    return (ordered or sorted(archived)), archived


def detect_outages(station, year, min_run=3, doy_range=None,
                   log=lambda *a, **k: None, workers=SEARCH_WORKERS):
    """
    探测某站某年里所有连续缺失段（≥min_run 天）。
    只要任一归档（IGS / EUREF）里有 obs 文件，当天就算可用。
    doy_range=(start, end) 可限定扫的天数范围（1-based，含端点）。
    workers>1 时按天并发检索 —— 原来一天一天串行，扫一年要约半小时，
    并发 + HEAD 模板之后通常几十秒搞定。
    返回 [{"start_doy":..., "end_doy":..., "days":...}, ...]
    """
    from concurrent.futures import ThreadPoolExecutor
    station = station.upper()
    year = int(year)
    is_leap = (year % 4 == 0 and year % 100 != 0) or (year % 400 == 0)
    total_days = 366 if is_leap else 365
    if doy_range is None:
        doy_range = (1, total_days)
    doys = list(range(doy_range[0], doy_range[1] + 1))

    # 预热模板：本地还没记过该站的文件名时，先花一次列目录的机会把它学到手，
    # 后面几百天就都能走 HEAD 了（0.2 秒/天 → 快一个数量级）。
    if workers > 1 and not _load_patterns().get(station):
        probes = [doys[len(doys) // 2], doys[0], doys[-1]]
        for pd in probes:
            try:
                hits = search_obs(station, year, pd, use_pattern=False)
            except Exception as e:
                hits = []
                log(f"  ! DOY{pd:03d} 预热查询异常：{e}")
            if hits:
                log(f"  · 已学到 {station} 的文件名模板（DOY{pd:03d}），"
                    f"后续 {len(doys) - 1} 天走快速探测")
                break

    avail = {}
    if workers > 1 and len(doys) > 1:
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=min(workers, len(doys))) as ex:
            futs = {ex.submit(search_obs, station, year, d): d for d in doys}
            for fu, d in futs.items():
                try:
                    avail[d] = bool(fu.result())
                except Exception as e:
                    log(f"  ! DOY{d:03d} 查询异常按缺失计：{e}")
                    avail[d] = False
        log(f"  · {len(doys)} 天可用性并发扫描完成，"
            f"耗时 {time.time() - t0:.1f}s（可用 {sum(avail.values())} 天）")
    else:
        for d in doys:
            try:
                avail[d] = bool(search_obs(station, year, d))
            except Exception as e:
                log(f"  ! DOY{d:03d} 查询异常按缺失计：{e}")
                avail[d] = False

    runs = []
    cur_start = None
    last_check = None
    for doy in doys:
        if not avail.get(doy):
            if cur_start is None:
                cur_start = doy
            last_check = doy
        else:
            if cur_start is not None:
                run_len = last_check - cur_start + 1
                if run_len >= min_run:
                    runs.append({"start_doy": cur_start,
                                 "end_doy": last_check,
                                 "days": run_len,
                                 "scanned_at": time.strftime("%Y-%m-%d")})
                cur_start = None
                last_check = None
    if cur_start is not None:
        run_len = last_check - cur_start + 1
        if run_len >= min_run:
            runs.append({"start_doy": cur_start,
                         "end_doy": last_check,
                         "days": run_len,
                         "scanned_at": time.strftime("%Y-%m-%d")})
    return runs


def update_outage_cache(stations, years, min_run=3, doy_range=None, log=print,
                        workers=SEARCH_WORKERS, force=False):
    """扫描一组站/年，写入档案。

    force=False（默认）时：档案里已有的 (站, 年) 直接复用本地结果、跳过重扫，
    省掉几十秒~几十分钟的重复网络扫描。想强制刷新某站某年，传 force=True
    （CLI 对应 --rescan）。注意：带 doy_range 的局部扫描语义不同，固定走重扫。
    """
    data = load_outages()
    data["version"] = 1
    for st in stations:
        st = st.upper()
        data["stations"].setdefault(st, {})
        for yr in years:
            yrk = str(yr)
            # 本地缓存复用：已扫过且非强制重扫就跳过（仅限全年扫描，局部扫描不复用）
            if not force and doy_range is None and yrk in data["stations"][st]:
                existing = data["stations"][st][yrk]
                n = len(existing) if isinstance(existing, list) else 0
                when = existing[0].get("scanned_at", "?") if n else "—"
                log(f"[skip] {st} {yr} 年：档案已有（{n} 段，扫描于 {when}），"
                    f"跳过（--rescan 可强制重扫）")
                continue
            label = (f"{yr} 年 DOY{doy_range[0]:03d}-{doy_range[1]:03d}"
                     if doy_range else f"{yr} 年全年")
            log(f"[scan] {st} {label} ...")
            runs = detect_outages(st, yr, min_run=min_run,
                                  doy_range=doy_range, log=log,
                                  workers=workers)
            # 记下扫描日期，方便日后判断缓存是否过期
            for r in runs:
                r.setdefault("scanned_at", time.strftime("%Y-%m-%d"))
            data["stations"][st][yrk] = runs
            log(f"  发现 {len(runs)} 段连续缺失（≥{min_run} 天）")
    data["scanned_through"] = time.strftime("%Y-%m-%d")
    save_outages(data)
    return data


def get_outage_warning(station, year, doy):
    """
    给定 (station, year, doy)，如果该天落在档案记录的某段缺失区间内，
    返回一条提示文案；否则 None。
    """
    data = load_outages()
    st_data = data.get("stations", {}).get(station.upper(), {})
    year_data = st_data.get(str(year), [])
    try:
        year = int(year); doy = int(doy)
    except Exception:
        return None
    for r in year_data:
        if r["start_doy"] <= doy <= r["end_doy"]:
            d_start = doy_to_date(year, r["start_doy"]).isoformat()
            d_end = doy_to_date(year, r["end_doy"]).isoformat()
            # 稀疏采样段：区间是推定跨度，需要如实告知
            if r.get("sparse"):
                return (f"⚠ {station.upper()} 在 {d_start} 至 {d_end} 这段"
                        f"（约 {r['days']} 天）没有观测数据"
                        f"（稀疏采样推定，记录于 {r.get('scanned_at','?')}），"
                        f"实际停机范围可能略大，建议换天或换站。")
            return (f"⚠ {station.upper()} 在 {d_start} 至 {d_end} 连续 {r['days']} 天"
                    f"无观测数据（档案记录于 {r.get('scanned_at','?')}），"
                    f"可能是站点停机/未上传，请换天或换站。")
    return None


# ---------------------------------------------------------------------------
# 解压（gunzip + Hatanaka），带回退
# ---------------------------------------------------------------------------
# 批量下载（fetch_batch）多线程并发解压时，hatanaka 库内部状态不保证
# 线程安全；进程内调用统一用这把锁串行化。子进程回退那条路反而不用锁——
# 见下面 out_temp 的唯一化处理（2026-10-20 压测发现的竞态：两个并发任务
# 曾把解压结果路径写进同一个固定文件 %TEMP%\_hat_result.txt，互相覆盖，
# 导致一个任务拿到另一个站的观测文件去检测，Anubis 因测站名不匹配闪退）。
_DECOMP_LOCK = threading.Lock()


def _hatanaka_decompress(path):
    """
    对 .gz / .crx / .crx.gz 做解压，返回解压后的最终文件路径。
    优先用当前进程的 hatanaka；没有就回退到 workbuddy venv 的 python。
    """
    # 0) 老日期的观测可能是 Unix compress 的 .YYd.Z：先解成 .YYd
    if path.upper().endswith(".Z"):
        path = _uncompress_z(path)

    # 1) 当前进程可用
    try:
        import hatanaka
        with _DECOMP_LOCK:
            return str(hatanaka.decompress_on_disk(path, delete=False,
                                                   skip_strange_epochs=True))
    except Exception:
        pass
    # 2) 回退到 workbuddy venv（已装 hatanaka）
    if os.path.isfile(WB_VENV_PY):
        import subprocess
        import tempfile
        # 关键：子进程把解压结果路径写进一个临时 ASCII 文件，主程序读它拿路径。
        # 不要用 stdout 打印——中文 Windows 下子进程会用 GBK 编码 print，
        # 主程序一用 utf-8 解码就崩（'utf-8' codec can't decode byte 0xc2 ...）。
        # ⚠ 结果文件必须每次调用唯一（mkstemp）：曾经用固定名
        # "%TEMP%\_hat_result.txt"，多线程并发时互相删除/覆盖，A 任务会读到
        # B 任务的解压结果路径（另一个站的文件）→ 拿错文件去检测。
        fd, out_temp = tempfile.mkstemp(prefix="_hat_result_", suffix=".txt")
        os.close(fd)
        code = (
            "import sys,hatanaka\n"
            "p=hatanaka.decompress_on_disk(sys.argv[1], delete=False,"
            " skip_strange_epochs=True)\n"
            "open(sys.argv[2],'w',encoding='utf-8').write(str(p))\n"
        )
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            subprocess.check_call(
                [WB_VENV_PY, "-c", code, path, out_temp],
                stderr=subprocess.STDOUT, timeout=180, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            with open(out_temp, "r", encoding="utf-8") as f:
                result_line = f.read().strip()
            if result_line and os.path.isfile(result_line):
                return result_line
            raise RuntimeError("回退解压未产出有效文件路径")
        except Exception as e:
            raise RuntimeError(f"hatanaka 回退解压失败：{e}")
        finally:
            if os.path.exists(out_temp):
                try:
                    os.remove(out_temp)
                except Exception:
                    pass
    # 3) 都没有：至少把 .gz 用 stdlib 解开（Hatanaka 部分解不了）
    if path.endswith(".gz"):
        out = path[:-3]
        with gzip.open(path, "rb") as f_in, open(out, "wb") as f_out:
            f_out.write(f_in.read())
        return out
    raise RuntimeError("未安装 hatanaka，且无法回退，解压失败。"
                       "请 pip install hatanaka 后重试。")


def _uncompress_z(path):
    """解 Unix compress 的 .Z（LZW，和 gzip 的 deflate 不是一回事，gzip 解不了）。

    BKG 上 2020 年以前的广播星历就是这种：IGS/BRDC/YYYY/DDD/brdcDDD0.YYn.Z。
    优先用当前进程的 ncompress，没有就回退 workbuddy venv（同 hatanaka 那套）。
    """
    out = path[:-2] if path.upper().endswith(".Z") else path + ".dec"
    if os.path.isfile(out) and os.path.getsize(out) > 0:
        return out
    try:
        import ncompress
        with open(path, "rb") as f:
            data = ncompress.decompress(f.read())
        with open(out, "wb") as f:
            f.write(data)
        return out
    except Exception:
        pass
    if os.path.isfile(WB_VENV_PY):
        import subprocess
        import tempfile
        code = ("import sys,ncompress\n"
                "open(sys.argv[2],'wb').write("
                "ncompress.decompress(open(sys.argv[1],'rb').read()))\n")
        try:
            subprocess.check_call([WB_VENV_PY, "-c", code, path, out],
                                  stderr=subprocess.STDOUT, timeout=180,
                                  creationflags=getattr(
                                      subprocess, "CREATE_NO_WINDOW", 0))
            if os.path.isfile(out) and os.path.getsize(out) > 0:
                return out
        except Exception as e:
            raise RuntimeError(f".Z 解压失败：{e}")
    raise RuntimeError("无法解压 .Z（需要 ncompress，且回退不可用）")


def gunzip_if_needed(path):
    if path.upper().endswith(".Z"):
        return _uncompress_z(path)
    if path.endswith(".gz") and not path.endswith(".crx.gz"):
        out = path[:-3]
        with gzip.open(path, "rb") as f_in, open(out, "wb") as f_out:
            f_out.write(f_in.read())
        return out
    return path


# ---------------------------------------------------------------------------
# 下载
# ---------------------------------------------------------------------------
UA = {"User-Agent": "GREAT-PVT-Fetcher/2.0"}


def _probe_range(url, timeout=HTTP_TIMEOUT):
    """探测服务器是否支持 Range 分段 + 拿文件总长度。

    用 Range: bytes=0-0 试探：返回 206 且带 Content-Range(bytes 0-0/总数)
    说明支持分段；返回 200 说明不支持，老老实实单线程下。
    """
    try:
        req = urllib.request.Request(url, headers=dict(UA, Range="bytes=0-0"))
        with urllib.request.urlopen(req, timeout=timeout) as r:
            cr = r.headers.get("Content-Range") or ""
            if r.status == 206 and "/" in cr:
                try:
                    return True, int(cr.split("/")[-1])
                except ValueError:
                    pass
            total = r.headers.get("Content-Length")
            return False, int(total) if total else 0
    except Exception:
        return False, 0


def _dl_segment(url, dest, start, end, timeout=HTTP_TIMEOUT, max_retry=4,
                log=print, idx=0, total=0):
    """下载 [start, end] 这一段（含端点），带断点续传重试。返回写的字节数。"""
    span = end - start + 1
    part = dest + f".seg{idx}"
    last = None
    for attempt in range(1, max_retry + 1):
        have = os.path.getsize(part) if os.path.isfile(part) else 0
        if have > span:                       # 残写的垃圾，重来
            have = 0
            try:
                os.remove(part)
            except Exception:
                pass
        headers = dict(UA)
        if have:
            headers["Range"] = f"bytes={start + have}-{end}"
        else:
            headers["Range"] = f"bytes={start}-{end}"
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(url, headers=headers),
                    timeout=timeout) as r, open(part, "ab" if have else "wb") as f:
                # ★ 关键校验：服务器必须按 Range 回 206、且起始字节对得上。
                # 有的镜像在高并发下会忽略 Range 直接回整份文件（HTTP 200），
                # 那样每个分片都会收到一份完整文件，拼出来是几倍大的坏文件
                # （2026-10-20 压测实测：4.1 MB 的文件被拼成 37.9 MB）。
                want_start = start + have
                if r.status != 206:
                    raise IOError("段 {} 服务器未按 Range 响应（HTTP {}）"
                                  .format(idx, r.status))
                cr = r.headers.get("Content-Range") or ""
                if cr and "bytes" in cr:
                    try:
                        got_start = int(cr.split("bytes")[-1].split("-")[0].strip())
                        if got_start != want_start:
                            raise IOError(
                                "段 {} 起始字节错位（要 {} 实到 {}）"
                                .format(idx, want_start, got_start))
                    except ValueError:
                        pass
                got = have
                while True:
                    chunk = r.read(1 << 20)   # 1 MB
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
            if got == span:
                return got
            if got > span:
                # 多收了字节 = 服务器忽略了 Range，这段必须整段作废重来
                have = 0
                try:
                    os.remove(part)
                except Exception:
                    pass
                last = IOError(f"段 {idx} 多收 {got}/{span} 字节，已作废重来")
            else:
                last = IOError(f"段 {idx} 仅收到 {got}/{span} 字节")
        except Exception as e:
            last = e
        # 短暂退避再重试，服务器 side 偶发断流
        time.sleep(min(0.4 * attempt, 2.0))
    raise IOError(f"段 {idx} 下载失败：{last}")


def _download_parallel(url, dest, total, log=print, threads=DL_THREADS):
    """多线程分段下载。成功返回 True，失败返回 False（调用方回退单线程）。"""
    from concurrent.futures import ThreadPoolExecutor
    threads = max(1, min(threads, max(1, total // DL_MIN_SPLIT) or 1))
    # 每段至少 256KB
    threads = min(threads, max(1, total // DL_MIN_SPLIT))
    step = total // threads
    bounds = []
    for i in range(threads):
        s = i * step
        e = (total - 1) if i == threads - 1 else (s + step - 1)
        bounds.append((i, s, e))
    parts = [dest + f".seg{i}" for i, _, _ in bounds]
    t0 = time.time()
    try:
        with ThreadPoolExecutor(max_workers=threads) as ex:
            futs = [ex.submit(_dl_segment, url, dest, s, e, HTTP_TIMEOUT, 4,
                              log, i, total) for i, s, e in bounds]
            for fu in futs:
                fu.result()          # 任一段失败就抛异常
        # 顺序拼接分片
        with open(dest, "wb") as out:
            for p in parts:
                with open(p, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        out.write(chunk)
        for p in parts:
            try:
                os.remove(p)
            except Exception:
                pass
        # ★ 拼完必须和总长度一致，否则整份作废走单线程（防止坏文件继续往下传）
        size = os.path.getsize(dest) if os.path.isfile(dest) else 0
        if size != total:
            try:
                os.remove(dest)
            except Exception:
                pass
            log(f"  ⚠ 并行拼接后大小不符（{size}/{total}），改走单线程续传…")
            return False
        dur = time.time() - t0
        log(f"  ✓ {os.path.basename(dest)}  {total/1024:.0f} KB"
            f"（{threads} 线程并行，{dur:.1f}s，"
            f"{total/1024/max(dur,0.01):.0f} KB/s）")
        return True
    except Exception as e:
        # 清理分片，交给上层走单线程续传的老路
        for p in parts:
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except Exception:
                pass
        log(f"  ⚠ 并行下载未成功（{e}），改走单线程续传…")
        return False


def download_file(url, dest, log=print, max_retry=5, parallel=True,
                  threads=None):
    """下载单个文件到 dest。

    优先走多线程分段（BKG 支持 Range，实测提速明显）；
    服务器不支持分段或小文件，自动退回【断点续传 + 重试】的单线程模式。
    url 以 ftp:// 开头时改走武大镜像的 FTP 通道。
    返回 dest 或 None（失败）。
    """
    if url.lower().startswith("ftp://"):
        m = _load_whu_mirror()
        if m:
            return m.ftp_download(url, dest, log=log)
    os.makedirs(os.path.dirname(dest), exist_ok=True)

    if parallel:
        ok_range, total = _probe_range(url)
        if ok_range and total >= DL_MIN_SPLIT and not os.path.isfile(dest + ".part"):
            if _download_parallel(url, dest, total, log,
                                  threads or DL_THREADS):
                if os.path.isfile(dest) and os.path.getsize(dest) == total:
                    return dest
                log("  ⚠ 并行下载产物大小不符，改走单线程续传…")
                try:
                    os.remove(dest)
                except Exception:
                    pass

    tmp = dest + ".part"
    last_err = None
    for attempt in range(1, max_retry + 1):
        have = os.path.getsize(tmp) if os.path.isfile(tmp) else 0
        headers = dict(UA)
        if have:
            headers["Range"] = f"bytes={have}-"
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT * 3) as r:
                total = (r.length or 0) + have
                mode = "ab" if have and r.status == 206 else "wb"
                got = 0 if mode == "wb" else have
                with open(tmp, mode) as f:
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
                        got += len(chunk)
            if total and got < total:
                raise IOError(f"IncompleteRead({got} / {total} bytes)")
            os.replace(tmp, dest)
            if total:
                log(f"  ✓ {os.path.basename(dest)}  {got/1024:.0f}/{total/1024:.0f} KB"
                    + (f"（第 {attempt} 次续传完成）" if attempt > 1 else ""))
            else:
                log(f"  ✓ {os.path.basename(dest)}  {got/1024:.0f} KB")
            return dest
        except Exception as e:
            last_err = e
            log(f"  ⚠ 第 {attempt}/{max_retry} 次下载中断（{e}），"
                + ("将从断点续传…" if os.path.isfile(tmp) else "重新开始…"))
    log(f"  ✗ 下载失败 {os.path.basename(dest)}：{last_err}")
    if os.path.isfile(tmp):
        try:
            os.remove(tmp)
        except Exception:
            pass
    return None


# ---------------------------------------------------------------------------
# 整理 + 生成 xml
# ---------------------------------------------------------------------------
def _find_model_src(root_hint):
    """在若干候选根目录的兄弟/子目录里找一个含 model/igs20_2290.atx 的目录"""
    software_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    roots = [os.path.dirname(root_hint), software_root,
             os.path.join(software_root, "sample_data")]
    seen = set()
    for base in roots:
        if not base or base in seen:
            continue
        seen.add(base)
        # base 本身或其直接子目录里找 model
        cand0 = os.path.join(base, "model", "igs20_2290.atx")
        if os.path.isfile(cand0):
            return os.path.join(base, "model")
        try:
            for name in sorted(os.listdir(base)):
                cand = os.path.join(base, name, "model", "igs20_2290.atx")
                if os.path.isfile(cand):
                    return os.path.join(base, name, "model")
        except Exception:
            pass
    return None


XML_TEMPLATE = """<?xml version='1.0' encoding='utf-8'?>
<config>
    <gen>
        <beg> {beg} </beg>
        <end> {end} </end>
        <int> 30                  </int>
        <sys> GPS </sys>
        <rec> {rec}               </rec>
        <est> FLT                 </est>
    </gen>

    <inputs>
        <rinexo> obs\\{obs} </rinexo>
        <rinexn> obs\\{nav} </rinexn>
        <rinexc> gnss\\{clk} </rinexc>
        <sp3>   gnss\\{sp3} </sp3>
        <de>  model\\jpleph_de405_great </de>
        <atx> model\\igs20_2290.atx </atx>
        <blq> model\\oceanload </blq>
        <eop> model\\poleut1 </eop>
    </inputs>

    <outputs append="false" verb="0">
        <log type="CONSOLE" name="ppp" level="INFO"/>
        <ppp> .\\result\\$(rec)-PPP_GPS_IGS </ppp>
        <flt> .\\result\\$(rec)-PPP_sta_DF_Float_GPS_IGS.flt </flt>
    </outputs>

    <gps sigma_C="0.6" sigma_L="0.01">
        <sat>
            G01 G02 G03 G04 G05 G06 G07 G08 G09 G10
            G11 G12 G13 G14 G15 G16 G17 G18 G19 G20
            G21 G22 G23 G24 G25 G26 G27 G28 G29 G30
            G31 G32
        </sat>
        <band> 1 2 </band>
        <freq> 1 2 </freq>
    </gps>
    <glo sigma_C="0.6" sigma_L="0.01">
        <sat>
            R01 R02 R03 R04 R05 R06 R07 R08 R09 R10
            R11 R12 R13 R14 R15 R16 R17 R18 R19 R20
            R21 R22 R23 R24
        </sat>
        <band> 1 2 </band>
        <freq> 1 2 </freq>
    </glo>
    <gal sigma_C="0.6" sigma_L="0.01">
        <sat>
            E01 E02 E03 E04 E05 E06 E07 E08 E09 E10
            E11 E12 E13 E14 E15 E16 E17 E18 E19 E20
            E21 E22 E23 E24 E25 E26 E27 E28 E29 E30
            E31 E32 E33 E34 E35 E36
        </sat>
        <band> 1 5 </band>
        <freq> 1 2 </freq>
    </gal>
    <bds sigma_C="0.6" sigma_L="0.01">
        <sat>
            C06 C07 C08 C09 C10
            C11 C12 C13 C14 C15 C16 C17 C18 C19 C20
            C21 C22 C23 C24 C25 C26 C27 C28 C29 C30
            C31 C32 C33 C34 C35 C36 C37 C38 C39
            C41 C42 C43 C44 C45 C46
        </sat>
        <band> 2 6 </band>
        <freq> 1 2 </freq>
    </bds>
    <qzs sigma_C="0.6" sigma_L="0.01">
        <sat>
            J01 J02 J03 J04
        </sat>
        <band> 1 2 </band>
        <freq> 1 2 </freq>
    </qzs>

    <process>
        <phase>                  true               </phase>
        <tropo>                  true               </tropo>
        <iono>                   true               </iono>
        <doppler>                false              </doppler>
        <tropo_model>            saastamoinen       </tropo_model>
        <sig_init_crd>           30                 </sig_init_crd>
        <sig_init_vel>           10                 </sig_init_vel>
        <sig_init_ztd>           10                 </sig_init_ztd>
        <sig_init_amb>           30                 </sig_init_amb>
        <sig_init_gal>           10                 </sig_init_gal>
        <sig_init_glo>           10                 </sig_init_glo>
        <sig_init_bds>           10                 </sig_init_bds>
        <sig_init_vion>          100                </sig_init_vion>
        <minimum_elev>           7                  </minimum_elev>
        <obs_combination>        RAW_ALL            </obs_combination>
        <max_res_norm>           3                  </max_res_norm>
        <crd_constr>             est                </crd_constr>
        <pos_kin>                false              </pos_kin>
        <min_sat>                5                  </min_sat>
        <obs_weight>             SINEL              </obs_weight>
        <bds_code_bias_corr>     true               </bds_code_bias_corr>
        <slip_model>             default            </slip_model>
        <frequency>              2                  </frequency>
    </process>

    <filter
        method_flt="srcf"
        noise_crd="0"
        noise_vel="1"
        noise_clk = "1000"
        noise_dclk="100"
        noise_vion="100"
        rndwk_ztd="6"
        rndwk_amb="0"
        rndwk_glo = "20"
        rndwk_gal = "20"
        rndwk_bds = "20"
        rndwk_gps = "20"
    />

    <ambiguity>
        <fix_mode> NO </fix_mode>
        <upd_mode> OSB </upd_mode>
        <part_fix> YES </part_fix>
        <part_fix_num> 4 </part_fix_num>
        <ratio> 2.0 </ratio>
        <set_refsat> YES </set_refsat>
        <min_common_time> 1 </min_common_time>
        <extra_widelane_decision maxdev = "0.07" maxsig = "0.10" alpha = "1000" />
        <widelane_decision maxdev = "0.25" maxsig = "0.12" alpha = "1000" />
        <narrowlane_decision maxdev = "0.35" maxsig = "0.12" alpha = "1000" />
    </ambiguity>

</config>
"""


# 多系统固定解模板：套在"多系统 SP3+CLK + OSB 相位偏差"上（source=cod 下载的
# COD0OPSFIN 那套，或 source=wum 用的 WUM0MGXFIN 那套）。
# 与上面的 GPS-only 模板的区别只有三处（也正是决定"能不能固定"的三处）：
#   1) <sys> 写上多系统（cod 用 GPS GAL GLO；wum 用 GPS GAL BDS GLO）；
#   2) <fix_mode> SEARCH </fix_mode> —— 打开模糊度搜索；
#   3) <bias> 指向 OSB 相位偏差文件 —— 没有它模糊度非整数，搜了也固定不了。
# 实测（AAER 2025080）：
#   GPS-only IGS 最终          → 固定率  0.0%、卫星 10.8 颗
#   COD 快速 + COD OSB         → 固定率 14.1%、卫星 16.8 颗
#   COD 最终 + COD OSB（默认） → 固定率 33.3%、卫星 16.8 颗
#   WUM MGEX 最终 + WUM OSB    → 固定率 98.8%、卫星 25.4 颗
XML_TEMPLATE_MULTI = """<?xml version='1.0' encoding='utf-8'?>
<config>
    <gen>
        <beg> {beg} </beg>
        <end> {end} </end>
        <int> 30                  </int>
        <sys> {sys}               </sys>
        <rec> {rec}               </rec>
        <est> FLT                 </est>
    </gen>

    <inputs>
        <rinexo> obs\\{obs} </rinexo>
        <rinexn> obs\\{nav} </rinexn>
        <rinexc> gnss\\{clk} </rinexc>
        <sp3>   gnss\\{sp3} </sp3>
        <de>  model\\jpleph_de405_great </de>
        <atx> model\\igs20_2290.atx </atx>
        <blq> model\\oceanload </blq>
        <eop> model\\poleut1 </eop>
        <bias> gnss\\{bia} </bias>
    </inputs>

    <outputs append="false" verb="0">
        <log type="CONSOLE" name="ppp" level="INFO"/>
        <ppp> .\\result\\$(rec)-PPP_{suffix} </ppp>
        <flt> .\\result\\$(rec)-PPP_sta_DF_Fixed_{suffix}.flt </flt>
    </outputs>

    <gps sigma_C="0.6" sigma_L="0.01">
        <sat>
            G01 G02 G03 G04 G05 G06 G07 G08 G09 G10
            G11 G12 G13 G14 G15 G16 G17 G18 G19 G20
            G21 G22 G23 G24 G25 G26 G27 G28 G29 G30
            G31 G32
        </sat>
        <band> 1 2 </band>
        <freq> 1 2 </freq>
    </gps>
    <glo sigma_C="0.6" sigma_L="0.01">
        <sat>
            R01 R02 R03 R04 R05 R06 R07 R08 R09 R10
            R11 R12 R13 R14 R15 R16 R17 R18 R19 R20
            R21 R22 R23 R24
        </sat>
        <band> 1 2 </band>
        <freq> 1 2 </freq>
    </glo>
    <gal sigma_C="0.6" sigma_L="0.01">
        <sat>
            E01 E02 E03 E04 E05 E06 E07 E08 E09 E10
            E11 E12 E13 E14 E15 E16 E17 E18 E19 E20
            E21 E22 E23 E24 E25 E26 E27 E28 E29 E30
            E31 E32 E33 E34 E35 E36
        </sat>
        <band> 1 5 </band>
        <freq> 1 2 </freq>
    </gal>
    <bds sigma_C="0.6" sigma_L="0.01">
        <sat>
            C06 C07 C08 C09 C10
            C11 C12 C13 C14 C15 C16 C17 C18 C19 C20
            C21 C22 C23 C24 C25 C26 C27 C28 C29 C30
            C31 C32 C33 C34 C35 C36 C37 C38 C39
            C41 C42 C43 C44 C45 C46
        </sat>
        <band> 2 6 </band>
        <freq> 1 2 </freq>
    </bds>
    <qzs sigma_C="0.6" sigma_L="0.01">
        <sat>
            J01 J02 J03 J04
        </sat>
        <band> 1 2 </band>
        <freq> 1 2 </freq>
    </qzs>

    <process>
        <phase>                  true               </phase>
        <tropo>                  true               </tropo>
        <iono>                   true               </iono>
        <doppler>                false              </doppler>
        <tropo_model>            saastamoinen       </tropo_model>
        <sig_init_crd>           30                 </sig_init_crd>
        <sig_init_vel>           10                 </sig_init_vel>
        <sig_init_ztd>           10                 </sig_init_ztd>
        <sig_init_amb>           30                 </sig_init_amb>
        <sig_init_gal>           10                 </sig_init_gal>
        <sig_init_glo>           10                 </sig_init_glo>
        <sig_init_bds>           10                 </sig_init_bds>
        <sig_init_vion>          100                </sig_init_vion>
        <minimum_elev>           7                  </minimum_elev>
        <obs_combination>        RAW_ALL            </obs_combination>
        <max_res_norm>           3                  </max_res_norm>
        <crd_constr>             est                </crd_constr>
        <pos_kin>                false              </pos_kin>
        <min_sat>                5                  </min_sat>
        <obs_weight>             SINEL              </obs_weight>
        <bds_code_bias_corr>     true               </bds_code_bias_corr>
        <slip_model>             default            </slip_model>
        <frequency>              2                  </frequency>
    </process>

    <filter
        method_flt="srcf"
        noise_crd="0"
        noise_vel="1"
        noise_clk = "1000"
        noise_dclk="100"
        noise_vion="100"
        rndwk_ztd="6"
        rndwk_amb="0"
        rndwk_glo = "20"
        rndwk_gal = "20"
        rndwk_bds = "20"
        rndwk_gps = "20"
    />

    <ambiguity>
        <fix_mode> SEARCH </fix_mode>
        <upd_mode> OSB </upd_mode>
        <part_fix> YES </part_fix>
        <part_fix_num> 4 </part_fix_num>
        <ratio> 2.0 </ratio>
        <set_refsat> YES </set_refsat>
        <min_common_time> 1 </min_common_time>
        <extra_widelane_decision maxdev = "0.07" maxsig = "0.10" alpha = "1000" />
        <widelane_decision maxdev = "0.25" maxsig = "0.12" alpha = "1000" />
        <narrowlane_decision maxdev = "0.35" maxsig = "0.12" alpha = "1000" />
    </ambiguity>

</config>
"""


def _bkg_obs_fallback(station, year, doy, obs_dir, log=print):
    """武大镜像缺站时，从 BKG 补一份观测文件到 obs_dir。

    武大镜像的日观测归档只同步了一部分测站（实测 2025 DOY080：武大 191 个文件，
    BKG 同期 900+ 个），所以"选武大"不能等于"只要武大"。真正的限流点在
    导航电文和精密产品上，这两样武大是齐的；观测缺失就由这里从 BKG 补。

    返回解压归一化后的观测文件路径；取不到返回 None。
    """
    station = station.upper()
    y = str(int(year))
    ddd = f"{int(doy):03d}"
    stamp = f"{y}{ddd}"
    try:
        hits = search_obs(station, year, doy)
    except Exception as e:  # noqa: BLE001
        log(f"  ⚠ BKG 补观测时检索失败：{e}")
        return None
    obs3 = [h for h in hits if h[3] == "obs3"]
    obs2 = [h for h in hits if h[3] == "obs2"]
    pick = (obs3 or obs2 or [None])[0]
    if not pick:
        log("  ✗ BKG 两个归档里也没有该站这一天的观测")
        return None
    archive, name, url, _kind = pick
    dest = os.path.join(obs_dir, name)
    log(f"  · BKG 补观测 [{archive}] {name} …")
    p = download_file(url, dest, log=log)
    if not p:
        log("  ✗ BKG 观测下载失败")
        return None
    try:
        final = _hatanaka_decompress(p)
    except Exception as e:  # noqa: BLE001
        log(f"  ⚠ Hatanaka 解压失败（{e}），保留原始文件")
        final = p
    ext = ".rnx" if _kind == "obs3" else ".25o"
    norm = os.path.join(obs_dir, f"{station}_{stamp}{ext}")
    if final != norm and os.path.isfile(final):
        try:
            os.replace(final, norm)
            final = norm
        except OSError:
            pass
    # 删掉 BKG 的原始压缩包（.crx.gz / .25d.gz），只留归一化后的裸文件
    try:
        if os.path.isfile(dest) and dest != final:
            os.remove(dest)
    except OSError:
        pass
    return final


def fetch(station, year, doy, out=None, log=print, with_xml=True, source="igs",
          mirror="bkg"):
    """
    一键获取某测站某天的数据并整理成 GREAT 可直接用的目录结构。
    out 缺省为 当前目录/sample_data/<STATION>_<YYYY><DDD>。
    source 选精密产品源（见 product_spec）："igs"=纯 GPS 浮点解，
    "cod"=多系统 + OSB 相位偏差，能出固定解。
    mirror="whu" 时改走武汉大学 IGS 数据中心（国内镜像，绕开 BKG 限流）；
    默认 "bkg" 下若导航电文被 BKG 限流，也会自动从武大镜像兜底。
    返回 out 目录路径（失败返回 None）。
    """
    station = station.upper()
    y = str(year)
    ddd = f"{int(doy):03d}"
    stamp = f"{y}{ddd}"
    if out is None:
        out = os.path.join(os.getcwd(), "sample_data", f"{station}_{stamp}")

    if mirror == "whu":
        m = _load_whu_mirror()
        if m:
            if source != "igs":
                log("ℹ 武大镜像只提供 IGS 最终产品（纯 GPS），"
                    "本次固定为 GPS_IGS 浮点解配置。")
            res = m.fetch_whu(station, year, doy, out=out,
                               with_xml=with_xml, source=source, log=log,
                               obs_fallback=_bkg_obs_fallback)
            if res:
                return res
            # 武大镜像的观测归档只同步了部分测站（不是全部 IGS 站都有），
            # 缺站时自动回退 BKG，把"限流避让"和"数据齐全"两头都顾上。
            log("  ⚠ 武大镜像上没有该站这一天的观测，自动回退 BKG 数据源重试。")
            mirror = "bkg"

    log(f"[检索] {station} {y} 年第 {ddd} 天 (GPS 周 {gps_week(year, doy)[0]})")

    # wum：不走网络，直接用本地攒好的 WUM MGEX 最终产品（唯一能到 ~98% 固定率的一套）
    wum_local = None
    if source == "wum":
        wum_local = find_local_wum(year, doy)
        if wum_local:
            log("  · 产品源：本地 WUM MGEX 最终产品（SP3+CLK+OSB）")
            for k in ("SP3", "CLK", "BIA"):
                log(f"      {k}: {wum_local[k]}")
            info = search(station, year, doy, "cod")     # 只为拿观测，产品不用
        else:
            log("  ⚠ 本地没找到 WUM0MGXFIN 那套产品，退回 COD 多系统产品（固定率约三成）。")
            log("     想用 WUM：把 WUM0MGXFIN_<YYYY><DDD>0000_01D_05M_ORB.SP3 /"
                " _30S_CLK.CLK / _01D_OSB.BIA 放进")
            log(f"     <软件根>/归档数据/mgex_products/{y}{ddd}/ 即可。")
            source = "cod"
            info = search(station, year, doy, source)
    else:
        info = search(station, year, doy, source)

    if not wum_local and not info["products"] and source != "igs":
        log(f"  ⚠ 产品源 [{source}] 上没有该天的产品，退回 IGS 最终产品。")
        source = "igs"
        info = search(station, year, doy, source)
    prod_hits = [] if wum_local else info["products"]

    obs_hits = info["obs"]
    if not obs_hits:
        warn = get_outage_warning(station, year, doy)
        if warn:
            log("  " + warn)
        log("  ✗ 在两个归档里都没找到该测站这一天的观测文件，"
            "请确认站名 / 年积日，或换 CDDIS 等其他镜像。")
        return None

    # ---- 选观测文件：优先 RINEX3，其次 RINEX2 ----
    obs3 = [h for h in obs_hits if h[3] == "obs3"]
    obs2 = [h for h in obs_hits if h[3] == "obs2"]
    pick_obs = (obs3 or obs2)[0]
    archive_obs, obs_name, obs_url, _ = pick_obs
    # ---- 选导航：优先混合，其次 GPS ----
    nav_mixed = [h for h in obs_hits if h[3] == "nav_mixed"]
    nav_gps = [h for h in obs_hits if h[3] == "nav_gps"]
    pick_nav = (nav_mixed or nav_gps or [None])[0]

    log(f"  · 观测：[{archive_obs}] {obs_name}")
    if pick_nav:
        log(f"  · 导航：[{pick_nav[0]}] {pick_nav[1]}")
    src_name = {"cod": "CODE 多系统 SP3+CLK+OSB（可出固定解，约三成）",
                "wum": "本地 WUM MGEX 最终（可出固定解，约 98%）",
                "igs": "IGS 最终 SP3+CLK（纯 GPS → 浮点解）"}.get(source, source)
    if source == "wum":
        log(f"  · 产品源：{src_name}")
    else:
        log(f"  · 产品源：{src_name}，命中 {len(prod_hits)} 个文件")

    # ---- 建目录 ----
    obs_dir = os.path.join(out, "obs")
    gnss_dir = os.path.join(out, "gnss")
    res_dir = os.path.join(out, "result")
    for d in (obs_dir, gnss_dir, res_dir):
        os.makedirs(d, exist_ok=True)

    # ---- 并行下载：观测 / 导航 / 精密产品一起下（原来是一个一个等）----
    from concurrent.futures import ThreadPoolExecutor

    obs_dest = os.path.join(obs_dir, obs_name)
    tasks = [(obs_url, obs_dest)]                    # 0 号固定是观测
    nav_i = None
    if pick_nav:
        nav_i = len(tasks)
        tasks.append((pick_nav[2], os.path.join(obs_dir, pick_nav[1])))
    prod_i = []                                      # (种类, 文件名, 任务下标)
    for kind, fname, url in prod_hits:
        prod_i.append((kind, fname, len(tasks)))
        tasks.append((url, os.path.join(gnss_dir, fname)))

    # 总连接数控制在 MAX_CONNS 以内，按文件数分配每个文件的线程数
    n_task = max(1, len(tasks))
    per_file = max(2, min(DL_THREADS, MAX_CONNS // n_task))
    log(f"  · 并发下载 {n_task} 个文件（每文件 {per_file} 线程）…")

    results = [None] * n_task
    _t0 = time.time()
    with ThreadPoolExecutor(max_workers=n_task) as ex:
        futs = {ex.submit(download_file, u, d, log, 5, True, per_file): i
                for i, (u, d) in enumerate(tasks)}
        for fu, i in futs.items():
            try:
                results[i] = fu.result()
            except Exception as e:
                log(f"  ✗ 下载任务 {i} 异常：{e}")
    log(f"  · 下载总耗时 {time.time() - _t0:.1f}s")

    # ---- 观测：解压 + 归一化文件名 ----
    if results[0]:
        final = _hatanaka_decompress(obs_dest)
        # 归一化文件名：obs/<STATION>_<YYYYDDD>.rnx
        ext = ".rnx" if pick_obs[3] == "obs3" else ".25o"
        obs_norm = os.path.join(obs_dir, f"{station}_{stamp}{ext}")
        if final != obs_norm and os.path.isfile(final):
            os.replace(final, obs_norm)
        elif not os.path.isfile(obs_norm) and os.path.isfile(final):
            obs_norm = final
        if os.path.isfile(obs_dest) and obs_dest != obs_norm:
            os.remove(obs_dest)          # 删掉 .crx.gz 原始包
        log(f"  → 观测已解压为 {os.path.basename(obs_norm)}")
    else:
        return None

    # ---- 导航：BKG 被限流时自动从武大镜像兜底 ----
    if pick_nav and not results[nav_i]:
        m = _load_whu_mirror()
        if m:
            nav_gz = os.path.join(obs_dir, f"{station}_{stamp}.nav.gz")
            if m.whu_retrieve_nav(year, doy, nav_gz, log=log):
                tasks[nav_i] = (tasks[nav_i][0], nav_gz)
                results[nav_i] = True
                log("  → 导航已从武大镜像兜底成功（BKG 限流避让）")
            else:
                log("  ⚠ 武大镜像也未取到导航，本次无导航文件。")
        else:
            log("  ⚠ 导航下载失败，且未找到 whu_mirror.py（武大镜像模块）。")

    # ---- 导航：解压 + 归一化 ----
    nav_norm = None
    if pick_nav and results[nav_i]:
        nav_dest = tasks[nav_i][1]
        final = gunzip_if_needed(nav_dest)
        nav_norm = os.path.join(obs_dir, f"{station}_{stamp}.nav")
        if final != nav_norm and os.path.isfile(final):
            os.replace(final, nav_norm)
        elif not os.path.isfile(nav_norm) and os.path.isfile(final):
            nav_norm = final
        if os.path.isfile(nav_dest) and nav_dest != nav_norm:
            os.remove(nav_dest)       # 删掉 .rnx.gz 原始包
        log(f"  → 导航已解压为 {os.path.basename(nav_norm)}")

    # ---- 精密产品（SP3 / CLK / 可选 OSB.BIA）解压 ----
    sp3_norm = clk_norm = bia_norm = None
    if wum_local:
        # 本地 WUM 产品直接拷进 gnss/，不用下载
        import shutil
        for kind in ("SP3", "CLK", "BIA"):
            src = wum_local[kind]
            dst = os.path.join(gnss_dir, os.path.basename(src))
            if os.path.abspath(src) != os.path.abspath(dst):
                shutil.copy2(src, dst)
            base = os.path.basename(dst)
            if kind == "SP3":
                sp3_norm = base
            elif kind == "CLK":
                clk_norm = base
            else:
                bia_norm = base
            log(f"  → 产品（本地）{base}")
    for kind, fname, i in prod_i:
        if not results[i]:
            continue
        dest = tasks[i][1]
        final = gunzip_if_needed(dest)   # .gz -> 去 .gz
        if os.path.isfile(dest) and dest != final:
            os.remove(dest)               # 删掉 .gz 原始包
        base = os.path.basename(final)
        if kind == "SP3":
            sp3_norm = base
        elif kind == "CLK":
            clk_norm = base
        elif kind == "BIA":
            bia_norm = base
        log(f"  → 产品 {base}")

    if not sp3_norm or not clk_norm:
        log("  ✗ 精密产品未下载完整（SP3/CLK 缺一不可），请检查网络或换源。")
        return None
    if source == "cod" and not bia_norm:
        # 没有相位偏差就不能固定，但至少还能出多系统浮点解 —— 提示但不中断
        log("  ⚠ 没拿到 OSB 相位偏差文件，本份数据只能出多系统浮点解（固定率会很低）。")

    # ---- 复制 model 目录（GREAT 解算必需）----
    model_src = _find_model_src(out)
    if model_src and not os.path.isdir(os.path.join(out, "model")):
        import shutil
        shutil.copytree(model_src, os.path.join(out, "model"))
        log(f"  → 已复制 model 目录（来自 {os.path.basename(os.path.dirname(model_src))}）")
    elif os.path.isdir(os.path.join(out, "model")):
        log("  · model 目录已存在，跳过复制")
    else:
        log("  ⚠ 未找到现成的 model 目录，请手动从其他 sample_data 复制 model/ 过来。")

    # ---- 生成 xml ----
    if with_xml:
        beg = doy_to_date(int(year), int(doy)).strftime("%Y-%m-%d 00:00:00")
        end = doy_to_date(int(year), int(doy)).strftime("%Y-%m-%d 23:59:30")
        common = dict(beg=beg, end=end, rec=station,
                      obs=os.path.basename(obs_norm),
                      nav=os.path.basename(nav_norm) if nav_norm else "",
                      sp3=sp3_norm, clk=clk_norm)
        if bia_norm and source == "wum":
            xml = XML_TEMPLATE_MULTI.format(bia=bia_norm, sys="GPS GAL BDS GLO",
                                            suffix="WUM_FIXED", **common)
            xml_name = f"GREAT_PPP_{station}_WUM_FIXED.xml"
        elif bia_norm and source == "cod":
            xml = XML_TEMPLATE_MULTI.format(bia=bia_norm, sys="GPS GAL GLO",
                                            suffix="MULTI_COD", **common)
            xml_name = f"GREAT_PPP_{station}_MULTI_COD.xml"
        else:
            xml = XML_TEMPLATE.format(**common)
            xml_name = f"GREAT_PPP_{station}_GPS_IGS.xml"
        xml_path = os.path.join(out, "xml", xml_name)
        os.makedirs(os.path.dirname(xml_path), exist_ok=True)
        with open(xml_path, "w", encoding="utf-8") as f:
            f.write(xml)
        log(f"  → 已生成配置 {os.path.basename(xml_path)}")
        log(f"\n完成！数据目录：\n  {out}\n解算命令：")
        log(f'  GREAT_PVT.exe -x xml/{os.path.basename(xml_path)}')
        log("（在 GUI 启动器里：选该目录为「数据目录」，刷新后选这份 xml 即可。）")
        if source == "wum":
            log("预期：四系统固定解，卫星约 25 颗、固定率约 98%。")
        elif source == "cod":
            log("预期：GPS+GAL+GLO 多系统固定解，卫星约 17 颗、固定率大约三成。")
            log("      想要 98% 那种固定率，用 --products wum（需本地已有 WUM 产品）。")
        else:
            log("预期：GPS-only 浮点解，卫星约 10 颗、固定率 0（纯 GPS 无法固定）。")
    return out


# ---------------------------------------------------------------------------
# 批量下载：多测站 × 多天，一把梭（批量质量检测/解算的前处理）
# ---------------------------------------------------------------------------
def parse_sites(text):
    """'BJFS ACRE, aaer' → ['BJFS','ACRE','AAER']（4 位字母/数字，去重保序）。"""
    if not text:
        return []
    out, seen = [], set()
    for p in re.split(r"[,，;；\s/、]+", str(text)):
        s = p.strip().upper()
        if not s:
            continue
        if not re.fullmatch(r"[A-Z0-9]{4}", s):
            raise ValueError("测站码『{}』不是 4 位字母/数字".format(p))
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out


def parse_doy_spec(text, year=None):
    """年积日范围：'80' / '80-85' / '80,81,83' / '80-85,90' → [80, 81, ...]"""
    s = str(text or "").strip()
    if not s:
        raise ValueError("年积日不能为空（写法如 80、80-85、80,81,83）")
    days = []
    for part in re.split(r"[,，;；]+", s):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d{1,3})\s*[-~—]\s*(\d{1,3})", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a > b:
                a, b = b, a
            if b - a > 400:
                raise ValueError("年积日跨度太大（{}~{}）".format(a, b))
            days.extend(range(a, b + 1))
            continue
        if not re.fullmatch(r"\d{1,3}", part):
            raise ValueError("看不懂的年积日写法：{}".format(part))
        days.append(int(part))
    out, seen = [], set()
    for d in days:
        if not (1 <= d <= 366):
            raise ValueError("年积日要在 1~366 之间（收到 {}）".format(d))
        if year and d == 366:
            try:
                import datetime as _dt
                _dt.date(int(year), 12, 31)
            except ValueError:
                raise ValueError("{} 年不是闰年，没有第 366 天".format(year))
        if d not in seen:
            seen.add(d)
            out.append(d)
    if not out:
        raise ValueError("年积日不能为空（写法如 80、80-85、80,81,83）")
    return out


def _safe_remove(path):
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def _decompress_chain(path, log=print):
    """下载后解压链：Unix .Z → gzip → Hatanaka(.crx / .NNd)。返回最终路径。

    中间产物（.Z / .gz / 没解完的 .NNd）用完就删——否则 batch_qc 递归扫描
    下载目录时，会把 `xxx.25d` 这种半成品也认成观测文件，同一测站跑两遍。
    """
    low = path.lower()
    if low.endswith(".z"):
        new = gunzip_if_needed(path)
        _safe_remove(path)
        path, low = new, new.lower()
    if low.endswith(".gz") and ".crx.gz" not in low:
        new = gunzip_if_needed(path)
        _safe_remove(path)
        path, low = new, new.lower()
    if "crx" in low or re.search(r"\.\d{2}d$", low):
        new = _hatanaka_decompress(path)
        if new != path:
            _safe_remove(path)
        path, low = new, new.lower()
    return path


def fetch_batch(items, out_root=None, log=print, workers=3,
                progress_cb=None, stop_check=None, mirror="bkg"):
    """批量下载若干 (测站, 年, 年积日) 的观测 + 广播星历。

    items    : [(station, year, doy), ...]（自动去重、站码大写化）
    out_root : 输出大包根目录；缺省 <当前目录>/batch_download_YYYYMMDD_HHMMSS
    workers  : 同时下载几个 (测站,天)（每个文件内部还会再分线程）
    progress_cb(done, total, station, year, doy, status, note)
    stop_check() : 返回 True 时不再启动新任务

    目录布局（下载完直接把这个大包目录指给 batch_qc 做批量质量检测）：
        <大包>/
          ├── BJFS_2025080/        每站一个小文件夹：解压后的观测（保留 BKG 原名）
          ├── ACRE_2025201/        （同上）
          ├── _nav/                多站共享的广播星历（同一天只下一份）
          ├── 批量下载汇总.csv      每个 (站,日) 的下载结果
          └── 未成功清单.txt        （有失败才写）

    返回 (results, out_root)；results 每项 dict：
        station/year/doy/status(OK/OK_NO_NAV/FAIL)/note/obs/nav/files
    """
    if mirror == "whu":
        m = _load_whu_mirror()
        if m:
            return m.fetch_whu_batch(items, out_root=out_root, workers=workers,
                                     log=log, progress_cb=progress_cb,
                                     stop_check=stop_check, with_products=False,
                                     obs_fallback=_bkg_obs_fallback)
        log("⚠ 未找到 whu_mirror.py（武大镜像模块），回退 BKG 数据源。")
    if mirror == "cddis":
        m = _load_cddis_mirror()
        if m:
            return m.fetch_cddis_batch(items, out_root=out_root, workers=workers,
                                      log=log, progress_cb=progress_cb,
                                      stop_check=stop_check, with_products=False)
        log("⚠ 未找到 cddis_mirror.py（CDDIS 镜像模块），回退 BKG 数据源。")
    import threading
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
        log("✗ 没有有效的 (测站,年,年积日) 可下载。")
        return [], out_root
    out_root = os.path.abspath(out_root or os.path.join(
        os.getcwd(), "batch_download_" + time.strftime("%Y%m%d_%H%M%S")))
    os.makedirs(out_root, exist_ok=True)
    nav_dir = os.path.join(out_root, "_nav")
    os.makedirs(nav_dir, exist_ok=True)

    nav_lock = threading.Lock()
    nav_done = {}                     # (y,d) -> 路径 / None
    results = [None] * total
    index = {k: i for i, k in enumerate(clean)}

    def _one(st, y, d):
        rec = {"station": st, "year": y, "doy": d, "status": "FAIL",
               "note": "", "obs": None, "nav": None, "files": 0}
        tag = "{} {}-{:03d}".format(st, y, d)
        if stop_check and stop_check():
            rec["note"] = "已中断（未启动）"
            return rec
        try:
            hits = search_obs(st, y, d)
        except Exception as e:
            rec["note"] = "检索失败：{}".format(e)
            return rec
        obs_hits = [h for h in hits if h[3] in ("obs3", "obs2")]
        if not obs_hits:
            warn = ""
            try:
                warn = get_outage_warning(st, y, d) or ""
            except Exception:
                pass
            rec["note"] = "BKG 两个归档里都没找到该站这一天的观测文件" + (
                "；" + warn if warn else "")
            return rec
        obs_hits.sort(key=lambda h: 0 if h[3] == "obs3" else 1)
        archive, name, url, kind = obs_hits[0]
        st_dir = os.path.join(out_root, "{}_{}{:03d}".format(st, y, d))
        os.makedirs(st_dir, exist_ok=True)
        dest = os.path.join(st_dir, name)
        log("[{}] 下载观测 {} …".format(tag, name))
        try:
            p = download_file(url, dest, log=log)
        except Exception as e:
            rec["note"] = "观测下载失败：{}".format(e)
            return rec
        if not p:
            rec["note"] = "观测下载失败（网络不通或文件不存在）"
            return rec
        try:
            final = _decompress_chain(p, log=log)
        except Exception as e:
            log("  ⚠ 解压失败（{}），已保留原始压缩文件".format(e))
            final = p
        rec["obs"] = final
        rec["files"] += 1
        log("[{}] 观测就绪：{}".format(tag, os.path.basename(final)))

        # ---- 导航：同一天的星历全站共享，只下一份 ----
        with nav_lock:
            cached = nav_done.get((y, d), "MISS")
        if cached and cached != "MISS":
            rec["nav"] = cached
        else:
            nav_pick = None
            navhits = [h for h in hits if h[3] in ("nav_mixed", "nav_gps")]
            if navhits:
                navhits.sort(key=lambda h: 0 if h[3] == "nav_mixed" else 1)
                nav_pick = navhits[0]
            else:
                try:
                    brdc = _brdc_nav_hit(y, d)
                except Exception:
                    brdc = None
                if brdc:
                    nav_pick = (brdc[0], brdc[1], brdc[2], "nav_mixed")
            if nav_pick:
                ndest = os.path.join(nav_dir, nav_pick[1])
                log("[{}] 下载星历 {} …".format(tag, nav_pick[1]))
                try:
                    np_ = download_file(nav_pick[2], ndest, log=log)
                except Exception:
                    np_ = None
                if np_:
                    try:
                        nfinal = _decompress_chain(np_, log=log)
                    except Exception:
                        nfinal = np_
                    with nav_lock:
                        nav_done[(y, d)] = nfinal
                    rec["nav"] = nfinal
                    rec["files"] += 1
                else:
                    with nav_lock:
                        nav_done[(y, d)] = None
        rec["status"] = "OK" if rec["nav"] else "OK_NO_NAV"
        if not rec["nav"]:
            rec["note"] = ("没拿到广播星历（只能跑多路径/信噪比类图；"
                           "或在批量检测里勾『缺星历时联网补 BRDC』）")
        return rec

    done_n = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = {ex.submit(_one, *k): k for k in clean}
        for fu in as_completed(futs):
            k = futs[fu]
            try:
                rec = fu.result()
            except Exception as e:
                rec = {"station": k[0], "year": k[1], "doy": k[2],
                       "status": "FAIL", "note": "异常：{}".format(e),
                       "obs": None, "nav": None, "files": 0}
            results[index[k]] = rec
            done_n += 1
            log("■ {} {}-{:03d} → {} {}".format(
                rec["station"], rec["year"], rec["doy"],
                rec["status"], rec["note"]))
            if progress_cb:
                try:
                    progress_cb(done_n, total, rec["station"], rec["year"],
                                rec["doy"], rec["status"], rec["note"])
                except Exception:
                    pass

    # ---- 汇总 ----
    csv_path = os.path.join(out_root, "批量下载汇总.csv")
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = _csv.writer(f)
        w.writerow(["测站", "年", "年积日", "结果", "观测文件", "星历文件",
                    "文件数", "说明"])
        for r in results:
            w.writerow([r["station"], r["year"], r["doy"], r["status"],
                        os.path.basename(r["obs"]) if r["obs"] else "",
                        os.path.basename(r["nav"]) if r["nav"] else "",
                        r["files"], r["note"]])
    bad = [r for r in results if r["status"] == "FAIL"]
    if bad:
        with open(os.path.join(out_root, "未成功清单.txt"), "w",
                  encoding="utf-8") as f:
            for r in bad:
                f.write("{}_{}{:03d}  {}\n".format(
                    r["station"], r["year"], r["doy"], r["note"]))
    n_ok = sum(1 for r in results if r["status"].startswith("OK"))
    log("批量下载完成：成功 {} / {}（其中 {} 个缺星历）。大包目录：{}".format(
        n_ok, total, sum(1 for r in results if r["status"] == "OK_NO_NAV"),
        out_root))
    log("汇总表：" + csv_path)
    return results, out_root


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _cli():
    import argparse
    ap = argparse.ArgumentParser(description="GREAT-PVT 数据获取助手")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_w = sub.add_parser("week", help="换算 GPS 周")
    p_w.add_argument("--year", required=True)
    p_w.add_argument("--doy", required=True, help="年积日")

    p_s = sub.add_parser("search", help="检索可用数据（网上检索）")
    p_s.add_argument("--station", required=True)
    p_s.add_argument("--year", required=True)
    p_s.add_argument("--doy", required=True)
    p_s.add_argument("--products", default="igs", choices=["igs", "cod", "wum"],
                     help="产品源：igs=IGS 最终(纯 GPS，浮点解)；"
                          "cod=CODE 多系统(可出固定解，约三成)；"
                          "wum=本地 WUM MGEX 最终(约 98%，需自备产品)")
    p_s.add_argument("--mirror", default="bkg", choices=["bkg", "whu"],
                     help="数据源：bkg=BKG 镜像(默认)；"
                          "whu=武汉大学 IGS 数据中心(国内不限流，绕开 BKG 限流)")

    p_f = sub.add_parser("fetch", help="下载并整理（程序自己调用）")
    p_f.add_argument("--station", required=True)
    p_f.add_argument("--year", required=True)
    p_f.add_argument("--doy", required=True)
    p_f.add_argument("--out", default=None, help="输出目录（缺省 sample_data/STATION_YYYYDDD）")
    p_f.add_argument("--products", default="igs", choices=["igs", "cod", "wum"],
                     help="产品源：igs=IGS 最终(纯 GPS，浮点解)；"
                          "cod=CODE 多系统(可出固定解，约三成)；"
                          "wum=本地 WUM MGEX 最终(约 98%，需自备产品)")
    p_f.add_argument("--mirror", default="bkg", choices=["bkg", "whu"],
                     help="数据源：bkg=BKG 镜像(默认)；"
                          "whu=武汉大学 IGS 数据中心(国内不限流，绕开 BKG 限流)")

    p_b = sub.add_parser("batch", help="批量下载多测站×多天的观测+广播星历（输出大包结构）")
    p_b.add_argument("--stations", required=True,
                     help="测站码，空格/逗号分隔，如 'BJFS ACRE AAER'")
    p_b.add_argument("--year", required=True)
    p_b.add_argument("--doy", required=True,
                     help="年积日：80 / 80-85 / 80,81,83")
    p_b.add_argument("--out", default=None, help="输出大包目录（缺省 ./batch_download_时间戳）")
    p_b.add_argument("--workers", type=int, default=3,
                     help="同时下载几个 (测站,天)（默认 3）")
    p_b.add_argument("--mirror", default="bkg", choices=["bkg", "whu"],
                     help="数据源：bkg=BKG 镜像(默认)；"
                          "whu=武汉大学 IGS 数据中心(国内不限流，绕开 BKG 限流)")

    p_o = sub.add_parser("outage", help="查看/扫描站点停机档案（连续≥N天无数据的时段）")
    p_o.add_argument("--station", help="只看这一站；不指定则看全部")
    p_o.add_argument("--year", type=int, help="只看这一年")
    p_o.add_argument("--scan", action="store_true",
                     help="扫描并写入档案（已有记录默认复用本地缓存，加 --rescan 强制重扫）")
    p_o.add_argument("--rescan", action="store_true",
                     help="强制重扫：即便档案里已有该站该年也重新扫描（默认复用本地缓存）")
    p_o.add_argument("--stations", default="BJFS,AAER,GODN,HARB",
                     help="扫描哪些站（逗号分隔，默认 BJFS,AAER,GODN,HARB）")
    p_o.add_argument("--years", default="2025,2026",
                     help="扫描哪几年（逗号分隔，默认 2025,2026）")
    p_o.add_argument("--min-run", type=int, default=3,
                     help="连续多少天才算停机段（默认 3 天）")
    p_o.add_argument("--workers", type=int, default=SEARCH_WORKERS,
                     help=f"并发检索线程数（默认 {SEARCH_WORKERS}，设为 1 则串行）")

    p_c = sub.add_parser("cache", help="管理本地检索缓存（应对检索提速）")
    p_c.add_argument("--clear", action="store_true", help="清空目录页缓存")
    p_c.add_argument("--patterns", action="store_true", help="打印已记住的文件名模板")

    args = ap.parse_args()

    if args.cmd == "cache":
        if args.clear:
            print(f"已清理 {clear_cache()} 个目录页缓存文件")
        pats = _load_patterns()
        if args.patterns or not args.clear:
            if not pats:
                print("（还没有记住任何文件名模板）")
            for st, rec in sorted(pats.items()):
                for arch, r in sorted(rec.items()):
                    kinds = ", ".join(f"{k}×{len(v)}"
                                      for k, v in (r.get("kinds") or {}).items())
                    sample = next(iter((r.get("kinds") or {}).values()), [""])[0]
                    print(f"  {st:5} [{arch:5}] 取自 {r.get('src_year')} 年第"
                          f"{r.get('src_doy')} 天  {kinds}"
                          f"\n          例：{sample}")
            print(f"\n缓存目录：{CACHE_ROOT}")
        return

    if args.cmd == "week":
        w, dow = gps_week(args.year, args.doy)
        print(f"{args.year} 年第 {int(args.doy):03d} 天 -> GPS 周 {w}（周内天 {dow}），"
              f"日期 {doy_to_date(int(args.year), int(args.doy))}")
        return

    if args.cmd == "search":
        info = search(args.station, args.year, args.doy, args.products,
                      mirror=args.mirror)
        print(f"\n=== {args.station.upper()} {args.year} 第 {args.doy} 天 | GPS 周 {info['gps_week']} ===")
        print("-- 观测 / 导航（按归档）--")
        for archive, name, url, kind in info["obs"]:
            print(f"  [{archive:6}] {kind:10} {name}")
        print(f"-- 精密产品（源：{args.products}）--")
        for kind, fname, url in info["products"]:
            print(f"  [{kind}] {fname}")
        if not info["obs"]:
            print("  （两个归档里都没找到该站这一天的文件）")
        return

    if args.cmd == "fetch":
        fetch(args.station, args.year, args.doy, args.out,
              source=getattr(args, "products", "igs"), mirror=args.mirror)

    if args.cmd == "batch":
        try:
            sites = parse_sites(args.stations)
            doys = parse_doy_spec(args.doy, year=int(args.year))
        except ValueError as e:
            print("✗ " + str(e))
            return
        if not sites:
            print("✗ 没有解析出有效测站码")
            return
        items = [(st, int(args.year), d) for st in sites for d in doys]
        print("批量下载：{} 个测站 × {} 天 = {} 个任务".format(
            len(sites), len(doys), len(items)))
        fetch_batch(items, args.out, workers=args.workers, mirror=args.mirror)

    if args.cmd == "outage":
        if args.scan:
            stations = [s.strip().upper() for s in args.stations.split(",") if s.strip()]
            years = [int(y) for y in args.years.split(",") if y.strip()]
            print(f"开始扫描 {len(stations)} 个站 × {len(years)} 个年..."
                  f"{'（强制重扫）' if args.rescan else '（已扫描的站/年复用本地缓存）'}")
            data = update_outage_cache(stations, years, min_run=args.min_run,
                                       log=print, workers=args.workers,
                                       force=args.rescan)
            print(f"\n完成。档案：{OUTAGE_FILE}")
        else:
            data = load_outages()
            stations = data.get("stations", {})
            if args.station:
                stations = {args.station.upper(): stations.get(args.station.upper(), {})}
            for st, st_data in stations.items():
                print(f"\n=== {st} ===")
                if not st_data:
                    print("  (无档案)")
                    continue
                for yr in sorted(st_data.keys()):
                    if args.year and int(yr) != args.year:
                        continue
                    runs = st_data[yr]
                    if not runs:
                        print(f"  {yr} 年: 无停机段记录")
                        continue
                    for r in runs:
                        d0 = doy_to_date(int(yr), r["start_doy"]).isoformat()
                        d1 = doy_to_date(int(yr), r["end_doy"]).isoformat()
                        print(f"  {yr} 年: {d0} → {d1}  ({r['days']} 天, "
                              f"扫描 {r.get('scanned_at','?')})")
            print(f"\n档案更新时间：{data.get('scanned_through','?')}")


def run_gui():
    """极简 tkinter GUI 入口，供双击 .py 时也能用"""
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, scrolledtext
    import threading

    root = tk.Tk()
    root.title("数据获取助手 - GREAT-PVT")
    root.geometry("640x520")

    # --- 输入区 ---
    frm = ttk.Frame(root, padding=10)
    frm.pack(fill=tk.X)

    ttk.Label(frm, text="测站 (4 字母大写):").grid(row=0, column=0, sticky=tk.W, pady=3)
    # 站名下接框：载入 BKG 全部活跃站，输入即自动补全
    _all_st, _arch = load_stations_list()
    ent_st = ttk.Combobox(frm, width=12, values=_all_st)
    ent_st.set("AAER")
    ent_st.grid(row=0, column=1, sticky=tk.W, padx=4)
    lbl_tip = ttk.Label(frm, text="", width=16)
    lbl_tip.grid(row=0, column=4, sticky=tk.W, padx=(6, 0))

    def _on_st(event=None):
        s = ent_st.get().strip().upper()
        if not s:
            lbl_tip.configure(text="")
        elif s in _arch:
            lbl_tip.configure(text="✓ 已有停机档案", foreground="#1E8449")
        elif _all_st and s not in _all_st:
            lbl_tip.configure(text="? 清单里没有", foreground="#C0392B")
        else:
            lbl_tip.configure(text="○ 未建档", foreground="#7F8C8D")

    ent_st.bind("<<ComboboxSelected>>", _on_st)
    ent_st.bind("<KeyRelease>", _on_st)
    _on_st()

    ttk.Label(frm, text="年份:").grid(row=0, column=2, sticky=tk.W, padx=(20, 0))
    ent_yr = ttk.Entry(frm, width=8); ent_yr.insert(0, "2025"); ent_yr.grid(row=0, column=3, sticky=tk.W, padx=4)

    ttk.Label(frm, text="年积日 DOY:").grid(row=1, column=0, sticky=tk.W, pady=3)
    ent_doy = ttk.Entry(frm, width=12); ent_doy.insert(0, "081"); ent_doy.grid(row=1, column=1, sticky=tk.W, padx=4)

    ttk.Label(frm, text="精密产品源:").grid(row=1, column=2, sticky=tk.W, padx=(20, 0))
    cb_src = ttk.Combobox(frm, width=30, state="readonly",
                          values=["cod  CODE多系统·固定率约30%",
                                  "wum  本地WUM·固定率约98%",
                                  "igs  IGS最终·纯GPS·浮点解"])
    cb_src.current(0)
    cb_src.grid(row=1, column=3, columnspan=2, sticky=tk.W, padx=4)
    _SRC = ("cod", "wum", "igs")

    def _source():
        return _SRC[cb_src.current()]

    ttk.Label(frm, text="下载镜像:").grid(row=2, column=0, sticky=tk.W, pady=3)
    cb_mir = ttk.Combobox(frm, width=30, state="readonly",
                          values=["bkg  BKG官方·导航有限流",
                                  "whu  武大国内镜像·不限流"])
    cb_mir.current(0)
    cb_mir.grid(row=2, column=3, columnspan=2, sticky=tk.W, padx=4)
    _MIR = ("bkg", "whu")

    def _mirror():
        return _MIR[cb_mir.current()]

    ttk.Label(frm, text="保存到:").grid(row=3, column=0, sticky=tk.W, pady=3)
    ent_out = ttk.Entry(frm, width=40)
    default_out = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "sample_data")
    ent_out.insert(0, default_out)
    ent_out.grid(row=3, column=1, columnspan=3, sticky=tk.W+tk.E, padx=4)

    def pick_out():
        d = filedialog.askdirectory(initialdir=ent_out.get() or default_out)
        if d:
            ent_out.delete(0, tk.END); ent_out.insert(0, d)
    ttk.Button(frm, text="浏览…", command=pick_out).grid(row=3, column=4, padx=4)

    frm.columnconfigure(1, weight=1)

    # --- 日志区 ---
    log = scrolledtext.ScrolledText(root, height=18, state=tk.DISABLED, wrap=tk.WORD)
    log.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 6))

    def emit(msg):
        def _w():
            log.configure(state=tk.NORMAL)
            log.insert(tk.END, msg + "\n")
            log.see(tk.END)
            log.configure(state=tk.DISABLED)
        root.after(0, _w)

    # --- 按钮 ---
    btns = ttk.Frame(root, padding=10)
    btns.pack(fill=tk.X)

    def do_search():
        try:
            st = ent_st.get().strip().upper(); yr = int(ent_yr.get()); doy = int(ent_doy.get())
        except ValueError:
            messagebox.showerror("输入有误", "年份和年积日必须是整数"); return
        if not re.fullmatch(r"[A-Za-z0-9]{4}", st):
            messagebox.showerror("输入有误", "测站名应为 4 位字母或数字（如 AAER、ZIM2）"); return
        def worker():
            emit(f"\n>>> 检索 {st} {yr} DOY{doy:03d} ...")
            try:
                info = search(st, yr, doy, _source(), mirror=_mirror())
                emit(f"    GPS 周 = {info['gps_week']}")
                emit("    -- 观测 / 导航 --")
                if not info["obs"]:
                    emit("      （未找到）")
                for archive, name, url, kind in info["obs"]:
                    emit(f"      [{archive:6}] {kind:10} {name}")
                emit(f"    -- 精密产品（源：{info.get('source', 'igs')}）--")
                for kind, fname, url in info["products"]:
                    emit(f"      [{kind}] {fname}")
                if not info["products"]:
                    emit("      （未找到）")
                if info.get("outage_warning"):
                    emit("    " + info["outage_warning"])
            except Exception as e:
                emit(f"!! 检索失败: {e}")
        threading.Thread(target=worker, daemon=True).start()

    def do_fetch():
        try:
            st = ent_st.get().strip().upper(); yr = int(ent_yr.get()); doy = int(ent_doy.get())
            out = ent_out.get().strip() or default_out
        except ValueError:
            messagebox.showerror("输入有误", "年份和年积日必须是整数"); return
        if not re.fullmatch(r"[A-Za-z0-9]{4}", st):
            messagebox.showerror("输入有误", "测站名应为 4 位字母或数字（如 AAER、ZIM2）"); return
        def worker():
            emit(f"\n>>> 下载并整理到 {out} ...")
            try:
                fetch(st, yr, doy, out, log=emit, source=_source(),
                      mirror=_mirror())
                emit(">>> 完成。可用 GREAT_PVT 启动器打开 result/")
            except Exception as e:
                emit(f"!! 下载失败: {e}")
        threading.Thread(target=worker, daemon=True).start()

    ttk.Button(btns, text="① 检索可用数据", command=do_search).pack(side=tk.LEFT, padx=4)
    ttk.Button(btns, text="② 下载并整理", command=do_fetch).pack(side=tk.LEFT, padx=4)
    ttk.Button(btns, text="关闭", command=root.destroy).pack(side=tk.RIGHT, padx=4)

    root.mainloop()


def _ensure_seed_patterns():
    """首次使用时把内置种子写进模板档案。

    - 整站缺失：整条补入，并标 verified=今天（这样直接走 HEAD，不用先列目录）。
    - 整站已有：做「类型级」合并——种子里的 obs/nav 类型若本地没有就补上
      （修掉一个潜在 bug：旧种子只记了 obs3，第一次检索靠 HEAD 会漏掉导航文件，
      导致 fetch 拿不到 .nav）。已核实过的记录不覆盖 verified/updated，
      避免把真实的过期计时刷掉。
    """
    try:
        data = _load_patterns()
        changed = False
        today = time.strftime("%Y-%m-%d")
        for st, rec in _SEED_PATTERNS.items():
            st = st.upper()
            existing = data.setdefault(st, {})
            for arch, r in rec.items():
                cur = existing.setdefault(arch, {})
                had_nothing = not cur.get("kinds")
                cur.setdefault("src_year", r["src_year"])
                cur.setdefault("src_doy", r["src_doy"])
                kinds = cur.setdefault("kinds", {})
                for kind, names in r.get("kinds", {}).items():
                    lst = kinds.setdefault(kind, [])
                    for nm in names:
                        if nm not in lst:
                            lst.append(nm)
                            changed = True
                if not cur.get("verified") and not cur.get("updated"):
                    cur["verified"] = today
                    cur.setdefault("updated", today)
                    changed = True
                if had_nothing:
                    changed = True
        if changed:
            _save_patterns(data)
    except Exception:
        pass


_ensure_seed_patterns()


if __name__ == "__main__":
    import sys
    _LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "启动日志.txt")
    try:
        if len(sys.argv) > 1:
            _cli()
        else:
            run_gui()
    except Exception:
        import time, traceback
        with open(_LOG, "a", encoding="utf-8") as _f:
            _f.write(f"\n[{time.strftime('%H:%M:%S')}] 数据获取助手 GUI 异常：\n")
            traceback.print_exc(file=_f)
        raise
