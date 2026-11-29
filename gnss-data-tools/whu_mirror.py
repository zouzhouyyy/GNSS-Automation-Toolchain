# -*- coding: utf-8 -*-
"""
whu_mirror.py —— 武汉大学 IGS 数据中心（国内镜像）下载模块
===========================================================

专治 BKG 对「导航电文（广播星历）批量下载」的限流：走武汉大学 IGS 数据中心
FTP（国内建、宽松不限流），失败自动回退法国 IGN。本模块自包含，仅依赖
Python 标准库（ftplib + gzip），可被 GREAT-PVT / 下载与高度角 / Anubis 三个
工具箱的「数据获取助手 / data_fetch」无缝 import，作为「武大国内镜像」数据源。

对外接口（供数据获取助手.py / data_fetch.py 调用）：
    search_whu(station, year, doy)            -> 与核心 search() 同构的 dict
    fetch_whu(station, year, doy, out, ...)   -> 与核心 fetch() 同布局的目录
    fetch_whu_batch(items, ...)               -> 与核心 fetch_batch() 同构结果
    whu_retrieve_nav(year, doy, dest_gz, log) -> 仅把武大 RINEX2 导航下到 dest_gz
                                                 （供 BKG 导航被限流时透明兜底）

输出布局与核心 fetch() 的 GPS_IGS 模式完全一致，文件名对上 GREAT 默认 xml：
    <OUT>/<STA>_<YYYY><DDD>/
        obs/    <STA>_<YYYYDDD>.25o      (RINEX2 观测)
        obs/    <STA>_<YYYYDDD>.nav      (RINEX2 GPS 导航电文)
        gnss/   IGS_orb.sp3              (IGS 最终精密轨道，改名)
        gnss/   IGS_clk.clk              (IGS 最终精密钟差，改名)
        xml/    GREAT_PPP_<STA>_GPS_IGS.xml
        model/  (从软件根复制)
        result/

说明：武大镜像的精密产品是 IGS 最终解（纯 GPS），所以本模块只生成 GPS_IGS
浮点解 xml；多系统固定解仍建议走 BKG 的 cod 源或本地 WUM 产品。
"""
import datetime
import ftplib
import gzip
import os
import re
import shutil
import threading
import time

# ---------------------------------------------------------------------------
# 镜像与目录模板
# ---------------------------------------------------------------------------
MIRRORS = [
    "igs.gnsswhu.cn",   # 武汉大学 IGS 数据中心（国内，首选，宽松不限流）
    "igs.ign.fr",       # 法国 IGN（兜底）
]


def _obs_dir(y, d, yy):
    return "/pub/gps/data/daily/{}/{:03d}/{}o".format(int(y), int(d), yy)


def _nav_dir(y):
    return "/pub/gps/data/daily/{}/brdc".format(int(y))


def _prod_dir(week):
    return "/pub/gps/products/{}".format(int(week))


PROD_ORB = [
    "IGS0OPSFIN_{yd}0000_01D_15M_ORB.SP3.gz",
    "IGS0OPSRAP_{yd}0000_01D_15M_ORB.SP3.gz",
    "IGS0OPSULT_{yd}0000_02D_15M_ORB.SP3.gz",
]
PROD_CLK = [
    "IGS0OPSFIN_{yd}0000_01D_30S_CLK.CLK.gz",
    "IGS0OPSRAP_{yd}0000_01D_30S_CLK.CLK.gz",
    "IGS0OPSULT_{yd}0000_02D_30S_CLK.CLK.gz",
]

HTTP_TIMEOUT = 60


def _rm(path):
    """安静地删文件（不存在也算成功）。"""
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass

# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------


def gps_week_dow(y, d):
    """返回 (gps_week, day_of_week) 给精密产品目录用。"""
    y = int(y)
    d = int(d)
    d0 = datetime.date(1980, 1, 6)
    cur = datetime.date(y, 1, 1) + datetime.timedelta(d - 1)
    delta = (cur - d0).days
    return delta // 7, delta % 7


def _ftp_connect(host, retries=3):
    for i in range(1, retries + 1):
        try:
            f = ftplib.FTP(host, timeout=HTTP_TIMEOUT)
            f.login("anonymous", "great_pvt@local")
            return f
        except Exception:  # noqa: BLE001
            if i == retries:
                return None
            time.sleep(2 * i)
    return None


def _ftp_get(host, path, local_gz, retries=3):
    """从 host 拉取 path 到 local_gz（必须是 .gz 落盘路径）。成功返回 True。"""
    for i in range(1, retries + 1):
        f = _ftp_connect(host)
        if f is None:
            return False
        try:
            with open(local_gz, "wb") as fp:
                f.retrbinary("RETR " + path, fp.write)
            f.quit()
            if os.path.getsize(local_gz) > 0:
                return True
            try:
                os.remove(local_gz)
            except OSError:
                pass
            return False
        except ftplib.error_perm:
            try:
                f.quit()
            except Exception:
                pass
            _rm(local_gz)
            return False  # 文件不存在（550）
        except Exception:  # noqa: BLE001
            try:
                f.quit()
            except Exception:
                pass
            if i == retries:
                # 最后一轮还失败：清掉半截文件，别留 0 字节垃圾
                _rm(local_gz)
                return False
            _rm(local_gz)
            time.sleep(2 * i)
    return False


def _gunzip(gz_path, out_path):
    with gzip.open(gz_path, "rb") as src, open(out_path, "wb") as dst:
        dst.write(src.read())
    try:
        os.remove(gz_path)
    except OSError:
        pass


def _whu_retrieve(cands, dest_gz, log=print):
    """cands: [(host, path), ...]；依次尝试，下到 dest_gz 返回 True。"""
    for host, path in cands:
        if _ftp_get(host, path, dest_gz):
            return True
        if log:
            log("      · {} 上未取到 {}".format(host, os.path.basename(path)))
    return False


# ---------------------------------------------------------------------------
# 三类数据下载（原语：下载到 .gz，由调用方决定是否解压）
# ---------------------------------------------------------------------------


def _ftp_list(host, path):
    """列 FTP 目录，返回文件名列表（失败返回空表）。"""
    try:
        f = ftplib.FTP(host, timeout=HTTP_TIMEOUT)
        f.login("anonymous", "great_pvt@local")
        lines = []
        f.dir(path, lines.append)
        try:
            f.quit()
        except Exception:
            pass
    except Exception:  # noqa: BLE001
        return []
    out = []
    for ln in lines:
        parts = ln.split()
        if parts and parts[-1].endswith(".gz"):
            out.append(parts[-1])
    return out


def _obs_dir_candidates(sta, year, doy, yy):
    """给出某站在武大日观测目录里可能用到的文件名（按优先级）。

    武大镜像的观测目录里混着两种命名：
      * RINEX2 短名  bjfs0800.25o.gz
      * RINEX3 长名  GODN00USA_R_20250800000_01D_30S_MO.rnx.gz
    短名优先（体积小、GREAT-PVT 的 xml 直接吃 RINEX2）；短名取不到时
    再列目录按站名前缀找长名。
    """
    sta_l = sta.lower()
    cands = ["{}{:03d}0.{:02d}o.gz".format(sta_l, doy, yy)]
    return cands


def _find_long_name(sta, year, doy, yy, log=print):
    """列武大日观测目录，找该站的 RINEX3 长名观测文件。找不到返回 None。"""
    sta_u = sta.upper()
    for host in MIRRORS:
        names = _ftp_list(host, _obs_dir(year, doy, yy))
        if not names:
            continue
        pref = sta_u[:4]
        for n in names:
            up = n.upper()
            # RINEX3 长名：前 4 位就是站码
            if up.startswith(pref) and ("_MO" in up or "_MO." in up):
                if log:
                    log("      · {} 上找到 RINEX3 长名观测 {}".format(host, n))
                return host, n
    return None


def whu_retrieve_obs(sta, year, doy, dest_gz, log=print):
    """把武大 RINEX2 观测（{sta}{ddd}0.{yy}o.gz）下到 dest_gz。返回 True/False。

    短名取不到时自动列目录找该站的 RINEX3 长名观测，仍取不到才返回 False。
    """
    sta_l = sta.lower()
    yy = int(year) % 100
    doy = int(doy)
    for fn in _obs_dir_candidates(sta, year, doy, yy):
        cands = [(h, "{}/{}".format(_obs_dir(year, doy, yy), fn))
                 for h in MIRRORS]
        if _whu_retrieve(cands, dest_gz, log):
            return True
    # 短名没有 → 找 RINEX3 长名
    hit = _find_long_name(sta, year, doy, yy, log)
    if hit:
        host, fn = hit
        if _ftp_get(host, "{}/{}".format(_obs_dir(year, doy, yy), fn), dest_gz):
            return True
    return False


def whu_retrieve_nav(year, doy, dest_gz, log=print):
    """把武大 RINEX2 导航电文（brdc{ddd}0.{yy}n.gz）下到 dest_gz。返回 True/False。
    供数据获取助手在 BKG 导航被限流时透明兜底——dest_gz 以 .gz 结尾即可。"""
    yy = int(year) % 100
    doy = int(doy)
    cands = [(h, "{}/{}.gz".format(_nav_dir(year),
                                   "brdc{:03d}0.{:02d}n".format(doy, yy)))
             for h in MIRRORS]
    return _whu_retrieve(cands, dest_gz, log)


def whu_retrieve_products(year, doy, gnss_dir, log=print):
    """下载 IGS 最终轨道/钟差到 gnss_dir 并解压改名。返回 (orb_path, clk_path)。"""
    year = int(year)
    doy = int(doy)
    week, _ = gps_week_dow(year, doy)
    yd = "{}{:03d}".format(year, doy)
    orb_out = os.path.join(gnss_dir, "IGS_orb.sp3")
    clk_out = os.path.join(gnss_dir, "IGS_clk.clk")
    orb = clk = None
    if not os.path.exists(orb_out):
        for tmpl in PROD_ORB:
            fn = tmpl.format(yd=yd)
            tmp = os.path.join(gnss_dir, fn)
            for h in MIRRORS:
                if _ftp_get(h, "{}/{}".format(_prod_dir(week), fn), tmp):
                    _gunzip(tmp, orb_out)
                    orb = orb_out
                    break
            if orb:
                break
    else:
        orb = orb_out
    if not os.path.exists(clk_out):
        for tmpl in PROD_CLK:
            fn = tmpl.format(yd=yd)
            tmp = os.path.join(gnss_dir, fn)
            for h in MIRRORS:
                if _ftp_get(h, "{}/{}".format(_prod_dir(week), fn), tmp):
                    _gunzip(tmp, clk_out)
                    clk = clk_out
                    break
            if clk:
                break
    else:
        clk = clk_out
    return orb, clk


# ---------------------------------------------------------------------------
# 检索（返回与核心 search() 同构的 dict，供 GUI 展示）
# ---------------------------------------------------------------------------


def search_whu(station, year, doy):
    """返回 {obs:[(archive,name,url,kind)...], products:[(kind,fname,url)...],
    source, gps_week, outage_warning}。url 仅用于展示。"""
    station = station.upper()
    year = int(year)
    doy = int(doy)
    yy = year % 100
    week, _ = gps_week_dow(year, doy)
    yd = "{}{:03d}".format(year, doy)
    obs_name = "{}{:03d}0.{:02d}o".format(station.lower(), doy, yy)
    obs_url = "ftp://igs.gnsswhu.cn{}/{}.gz".format(
        _obs_dir(year, doy, yy), obs_name)
    obs = [("WHU", obs_name, obs_url, "obs2")]
    nav_name = "brdc{:03d}0.{:02d}n".format(doy, yy)
    nav_url = "ftp://igs.gnsswhu.cn{}/{}.gz".format(_nav_dir(year), nav_name)
    obs.append(("WHU", nav_name, nav_url, "nav_gps"))
    products = []
    for fn in ("IGS0OPSFIN_{}0000_01D_15M_ORB.SP3.gz".format(yd),
               "IGS0OPSFIN_{}0000_01D_30S_CLK.CLK.gz".format(yd)):
        products.append(("SP3" if fn.endswith("SP3.gz") else "CLK",
                         fn[:-3],  # 去掉 .gz 展示原名
                         "ftp://igs.gnsswhu.cn{}/{}".format(_prod_dir(week), fn)))
    return {"obs": obs, "products": products, "source": "igs",
            "gps_week": week, "outage_warning": None}


def search_whu_obs(station, year, doy):
    """给 Anubis 单站下载页用：返回 [(archive, fname, ftp_url, kind), ...]。

    与核心 search_obs() 同构，区别：
      * 文件名带 .gz 后缀（下载后按常规 gunzip 流程走）
      * kind 沿用 obs2 / nav_gps，Anubis 的自动填表能直接认
      * 武大镜像的观测是裸 RINEX2（bjfs0800.25o.gz），不是 Hatanaka，
        所以解压一次就到位，不会被误判成要再解一层
    """
    station = station.upper()
    year = int(year)
    doy = int(doy)
    yy = year % 100
    obs_name = "{}{:03d}0.{:02d}o.gz".format(station.lower(), doy, yy)
    obs_url = "ftp://igs.gnsswhu.cn{}/{}".format(
        _obs_dir(year, doy, yy), obs_name)
    nav_name = "brdc{:03d}0.{:02d}n.gz".format(doy, yy)
    nav_url = "ftp://igs.gnsswhu.cn{}/{}".format(_nav_dir(year), nav_name)
    return [("WHU", obs_name, obs_url, "obs2"),
            ("WHU", nav_name, nav_url, "nav_gps")]


def ftp_download(url, dest, log=print, retries=3):
    """下载 ftp://host/path 到 dest（落地即最终文件，.gz 由调用方解压）。

    与核心 download_file() 的 HTTP 版配套：url 以 ftp:// 开头时走这里。
    返回 dest 或 None（失败）。
    """
    if not url.lower().startswith("ftp://"):
        return None
    rest = url[6:]
    if "/" not in rest:
        return None
    host, path = rest.split("/", 1)
    path = "/" + path
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    for i in range(1, retries + 1):
        try:
            f = ftplib.FTP(host, timeout=HTTP_TIMEOUT)
            f.login("anonymous", "great_pvt@local")
            try:
                with open(dest, "wb") as fp:
                    f.retrbinary("RETR " + path, fp.write)
            finally:
                try:
                    f.quit()
                except Exception:
                    pass
            if os.path.getsize(dest) > 0:
                if log:
                    log("  ✓ {}  {:.0f} KB（武大镜像 FTP）".format(
                        os.path.basename(dest),
                        os.path.getsize(dest) / 1024))
                return dest
        except Exception as e:  # noqa: BLE001
            if log:
                log("  ⚠ 第 {}/{} 次 FTP 下载失败（{}）".format(i, retries, e))
            time.sleep(1.5 * i)
    try:
        if os.path.isfile(dest):
            os.remove(dest)
    except OSError:
        pass
    if log:
        log("  ✗ 下载失败 {}（武大镜像）".format(os.path.basename(dest)))
    return None


# ---------------------------------------------------------------------------
# model 目录定位 + GPS_IGS xml 模板（与核心 XML_TEMPLATE 一致）
# ---------------------------------------------------------------------------


def _find_model_src(out):
    cur = os.path.dirname(os.path.abspath(out))
    for _ in range(5):
        cand = os.path.join(cur, "model")
        if os.path.isdir(cand):
            return cand
        sib = os.path.join(cur, "sample_data")
        if os.path.isdir(sib):
            for name in os.listdir(sib):
                m = os.path.join(sib, name, "model")
                if os.path.isdir(m):
                    return m
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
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


def _write_gps_igs_xml(out, station, year, doy, stamp, obs_base, nav_base,
                       sp3_base, clk_base, log=print):
    year = int(year)
    doy = int(doy)
    beg = datetime.date(year, 1, 1) + datetime.timedelta(doy - 1)
    beg_s = beg.strftime("%Y-%m-%d 00:00:00")
    end_s = beg.strftime("%Y-%m-%d 23:59:30")
    xml = XML_TEMPLATE.format(
        beg=beg_s, end=end_s, rec=station,
        obs=obs_base, nav=nav_base, sp3=sp3_base, clk=clk_base)
    xml_dir = os.path.join(out, "xml")
    os.makedirs(xml_dir, exist_ok=True)
    xml_path = os.path.join(xml_dir, "GREAT_PPP_{}_GPS_IGS.xml".format(station))
    with open(xml_path, "w", encoding="utf-8") as f:
        f.write(xml)
    if log:
        log("  → 已生成配置 {}".format(os.path.basename(xml_path)))
        log("  解算命令：GREAT_PVT.exe -x xml/{}".format(os.path.basename(xml_path)))


# ---------------------------------------------------------------------------
# 单站单天拉取（与核心 fetch() 同布局）
# ---------------------------------------------------------------------------


def fetch_whu(station, year, doy, out=None, with_xml=True, source="igs",
              log=print, obs_fallback=None):
    """武大镜像一站式获取：观测 + 导航 + IGS 最终产品，按 GREAT 目录结构归位。

    obs_fallback: 可选回调 (station, year, doy, obs_dir, log) -> 文件路径。
        武大镜像的日观测归档只同步了部分测站（2025 DOY080 只有 191 个文件，
        同期 BKG 有 900+ 个），所以"观测缺失"是常态。此时交给调用方从 BKG 补，
        而导航电文和精密产品继续走武大（这才是绕开 BKG 限流的关键）。
    返回 out 目录（失败返回 None）。source 目前固定走 IGS 最终（GPS 浮点解）。"""
    station = station.upper()
    y = str(int(year))
    ddd = "{:03d}".format(int(doy))
    stamp = "{}{}".format(y, ddd)
    if out is None:
        out = os.path.join(os.getcwd(), "sample_data",
                           "{}_{}".format(station, stamp))

    if log:
        log("[武大镜像] {} {} 年第 {} 天 (GPS 周 {})".format(
            station, y, ddd, gps_week_dow(year, doy)[0]))

    obs_dir = os.path.join(out, "obs")
    gnss_dir = os.path.join(out, "gnss")
    res_dir = os.path.join(out, "result")
    for d_ in (obs_dir, gnss_dir, res_dir):
        os.makedirs(d_, exist_ok=True)

    # 观测（RINEX2）
    obs_base = "{}_{}.25o".format(station, stamp)
    obs_final = os.path.join(obs_dir, obs_base)
    if not os.path.exists(obs_final):
        tmp = obs_final + ".gz"
        if whu_retrieve_obs(station, year, doy, tmp, log):
            _gunzip(tmp, obs_final)
        else:
            # 武大镜像的观测归档不全（只同步了一部分测站）→ 交给调用方从 BKG 补
            alt = None
            if obs_fallback:
                if log:
                    log("  · 武大镜像无该站观测，转从 BKG 补取")
                try:
                    alt = obs_fallback(station, year, doy, obs_dir, log)
                except Exception as e:  # noqa: BLE001
                    if log:
                        log("  ⚠ BKG 补观测失败：{}".format(e))
                    alt = None
            if alt:
                obs_final = alt
                obs_base = os.path.basename(alt)
                # 清掉武大失败留下的 0 字节占位
                _rm(obs_final + ".gz")
            else:
                if log:
                    log("  ✗ 观测下载失败（武大/IGN 均无该站该天观测）")
                return None
    if log:
        log("  → 观测已就绪 {}".format(obs_base))

    # 导航（RINEX2，归一到 obs/<STA>_<stamp>.nav）
    nav_base = "{}_{}.nav".format(station, stamp)
    nav_final = os.path.join(obs_dir, nav_base)
    if not os.path.exists(nav_final):
        tmp = nav_final + ".gz"
        if whu_retrieve_nav(year, doy, tmp, log):
            _gunzip(tmp, nav_final)
        else:
            if log:
                log("  ⚠ 导航下载失败（仍可解算，但仅能做部分分析）")
    else:
        if log:
            log("  · 导航已存在，跳过")
    if log and os.path.exists(nav_final):
        log("  → 导航已就绪 {}".format(nav_base))

    # 精密产品（IGS 最终）
    orb, clk = whu_retrieve_products(year, doy, gnss_dir, log)
    if not (orb and clk):
        if log:
            log("  ✗ 精密产品未下载完整（SP3/CLK 缺一不可）")
        return None
    if log:
        log("  → 产品已就绪 {} / {}".format(os.path.basename(orb),
                                          os.path.basename(clk)))

    # model 目录
    model_src = _find_model_src(out)
    if model_src and not os.path.isdir(os.path.join(out, "model")):
        try:
            shutil.copytree(model_src, os.path.join(out, "model"))
            if log:
                log("  → 已复制 model 目录（来自 {}）".format(
                    os.path.basename(os.path.dirname(model_src))))
        except Exception:  # noqa: BLE001
            if log:
                log("  ⚠ model 目录复制失败，请手动补齐")
    elif os.path.isdir(os.path.join(out, "model")):
        if log:
            log("  · model 目录已存在，跳过")
    else:
        if log:
            log("  ⚠ 未找到现成 model 目录，请手动从其他 sample_data 复制")

    if with_xml:
        _write_gps_igs_xml(out, station, year, doy, stamp, obs_base, nav_base,
                           os.path.basename(orb), os.path.basename(clk), log)

    if log:
        log("\n完成！数据目录：\n  {}\n（预期：GPS-only 浮点解，卫星约 10 颗）"
            .format(out))
    return out


# ---------------------------------------------------------------------------
# 批量拉取（与核心 fetch_batch() 同构结果，供 Anubis 批量下载页调用）
# ---------------------------------------------------------------------------


def fetch_whu_batch(items, out_root=None, workers=3, log=print,
                    progress_cb=None, stop_check=None, with_products=False,
                    obs_fallback=None):
    """items: [(station, year, doy), ...]。返回 (results, out_root)。
    results 每项 dict：station/year/doy/status(OK/OK_NO_NAV/FAIL)/note/obs/nav/files
    默认只下 obs+nav（Anubis 质量检测够用）；with_products=True 额外下 IGS 产品。
    obs_fallback: 可选回调 (station, year, doy, obs_dir, log) -> 文件路径，
        用于武大镜像缺站时从 BKG 补观测。"""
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
                if whu_retrieve_obs(st, y, d, tmp, log):
                    _gunzip(tmp, obs_final)
                else:
                    # 武大镜像观测归档不全 → 交给调用方从 BKG 补
                    alt = None
                    if obs_fallback:
                        try:
                            alt = obs_fallback(st, y, d, obs_dir, log)
                        except Exception as e:  # noqa: BLE001
                            if log:
                                log("  ⚠ BKG 补观测失败：{}".format(e))
                            alt = None
                    if alt:
                        obs_final = alt
                    else:
                        rec["note"] = "观测下载失败（武大/IGN/BKG 均无该站该天观测）"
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
                if whu_retrieve_nav(y, d, tmp, log):
                    _gunzip(tmp, nav_final)
            if os.path.exists(nav_final):
                rec["nav"] = nav_final
                rec["files"] += 1
                if log:
                    log("[{}] 导航就绪：{}".format(tag, nav_base))
            # 产品（可选）
            if with_products:
                orb, clk = whu_retrieve_products(y, d, gnss_dir, log)
                if orb and clk:
                    rec["files"] += 2
            rec["status"] = "OK" if rec["nav"] else "OK_NO_NAV"
            if not rec["nav"]:
                rec["note"] = ("没拿到广播星历（只能跑多路径/信噪比类图；"
                               "或勾『缺星历时联网补 BRDC』）")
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
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = _csv.writer(f)
        w.writerow(["测站", "年", "年积日", "结果", "观测文件", "星历文件",
                    "文件数", "说明"])
        for r in results:
            w.writerow([r["station"], r["year"], r["doy"], r["status"],
                        os.path.basename(r["obs"]) if r["obs"] else "",
                        os.path.basename(r["nav"]) if r["nav"] else "",
                        r["files"], r["note"]])
    n_ok = sum(1 for r in results if r["status"].startswith("OK"))
    if log:
        log("批量下载完成（武大镜像）：成功 {} / {}（其中 {} 个缺星历）。大包目录：{}"
            .format(n_ok, total,
                    sum(1 for r in results if r["status"] == "OK_NO_NAV"),
                    out_root))
        log("汇总表：" + csv_path)
    return results, out_root


if __name__ == "__main__":
    import sys
    print("whu_mirror 是 import 模块，不直接运行。")
    print("请用 数据获取助手.py --mirror whu ... 调用，或 import whu_mirror。")
    sys.exit(0)
