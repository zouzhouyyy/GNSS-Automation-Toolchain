# -*- coding: utf-8 -*-
"""
pyrtk_spp_run.py 鈥斺€?绾?Python 鍗曠偣瀹氫綅杩愯鍣紙鍛戒护琛屽皝瑁咃級
================================================================
鎶?GREAT-PVT 鐨勩€孭ython 鍗曠偣瀹氫綅銆嶅紩鎿庯紙pyrtk_gnss.spp锛夊寘鎴愪竴涓皬鍛戒护琛岀▼搴忥紝
鐢?GREAT_PVT鍚姩鍣?py 鐢ㄥ瓙杩涚▼鏂瑰紡璋冪敤锛?
  * 杩涘害/鏃ュ織瀹炴椂鎵撳埌 stdout锛堝惎鍔ㄥ櫒浼氬洖鏄惧埌杩愯鏃ュ織锛夛紱
  * 閫€鍑虹爜 0 琛ㄧず鎴愬姛锛岄潪 0 琛ㄧず澶辫触锛?
  * 鎴愬姛浜у嚭 RTKLIB 鍚屾牸寮?.pos锛屼氦缁?rtklib_plot.py 鍑哄浘銆?

鍏抽敭鐐癸細杩欎竴濂楀畬鍏ㄤ笉渚濊禆 RTKLIB 鐨?exe锛屼篃涓嶉渶瑕佽仈缃?涓嬭浇锛?
鍙鏈満鑳借窇 Python锛堜笖鍚岀洰褰曠殑 pyrtk_gnss.py 鍦級灏辫兘鐢ㄣ€?
"""
import os
import sys
import argparse

# 璁╂湰鑴氭湰鏃犺琚摢涓伐浣滅洰褰曡皟鐢紝閮借兘鎵惧埌鍚岀洰褰曠殑 pyrtk_gnss.py锛?
# 鍚屾椂鍏煎鏃у竷灞€锛堟簮鐮?Python鍒嗘瀽浠ｇ爜/ 涓?GUI鍚姩鍣? 鍒嗗紑鏀剧疆鐨勬儏鍐碉級銆?
_HERE = os.path.dirname(os.path.abspath(__file__))
_OLD_PYRTK_DIR = os.path.normpath(os.path.join(_HERE, "..", "Python鍒嗘瀽浠ｇ爜"))
for _d in (_HERE, _OLD_PYRTK_DIR):
    if os.path.isfile(os.path.join(_d, "pyrtk_gnss.py")) and _d not in sys.path:
        sys.path.insert(0, _d)

import pyrtk_gnss as G  # noqa: E402


def main():
    ap = argparse.ArgumentParser(
        description="绾?Python 鍗曠偣瀹氫綅锛圙REAT-PVT 鍐呯疆锛屽厤涓嬭浇 RTKLIB锛?)
    ap.add_argument("--obs", required=True, help="RINEX 瑙傛祴鏂囦欢(.obs/.??o/.crx)")
    ap.add_argument("--nav", required=True, help="骞挎挱鏄熷巻(.nav/.??n)")
    ap.add_argument("--sp3", default="", help="SP3 绮惧瘑鏄熷巻(鍙€夛紝缁欏垯浼樺厛鐢?")
    ap.add_argument("--out", required=True, help="杈撳嚭 .pos 璺緞")
    ap.add_argument("--el", type=float, default=15.0, help="鎴楂樺害瑙?搴?")
    ap.add_argument("--iono", choices=["klob", "off"], default="klob",
                    help="鐢电灞傛敼姝ｏ細klob=Klobuchar锛宱ff=鍏抽棴")
    ap.add_argument("--trop", action="store_true", help="寮€鍚?Saastamoinen 瀵规祦灞傛敼姝?)
    ap.add_argument("--maxepoch", type=int, default=0,
                    help="鏈€澶氳В绠楀巻鍏冩暟(0=鍏ㄩ儴)")
    args = ap.parse_args()

    def log(s):
        print("[pyrtk] " + s, flush=True)

    def prog(n):
        print("epoch %d" % n, flush=True)

    log("鍔犺浇瑙傛祴鏂囦欢锛?s" % args.obs)
    log("鍔犺浇鏄熷巻鏂囦欢锛?s" % args.nav)
    if args.sp3:
        log("浣跨敤 SP3 绮惧瘑鏄熷巻锛?s" % args.sp3)
    log("鍙傛暟锛歟l_min=%.1f  鐢电灞?%s  瀵规祦灞?%s"
        % (args.el, "Klobuchar" if args.iono == "klob" else "鍏抽棴",
           "寮€" if args.trop else "鍏?))

    res = G.spp(
        args.obs, args.nav,
        out_path=args.out,
        el_min=args.el,
        iono_mode=args.iono,
        trop=args.trop,
        sp3_path=args.sp3 or None,
        max_epoch=args.maxepoch or None,
        log=log,
        progress=prog,
    )

    n = res.get("n", 0)
    if n == 0:
        print("[pyrtk] 娌℃湁瑙ｅ嚭浠讳綍鍘嗗厓锛岃妫€鏌ヨ娴?鏄熷巻鏄惁鍖归厤銆佹埅姝㈤珮搴﹁鏄惁杩囬珮銆?,
              flush=True)
        return 1
    print("DONE epochs=%d" % n, flush=True)
    print("POS=%s" % os.path.abspath(args.out), flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print("[pyrtk] 杩愯澶辫触锛?s" % e, flush=True)
        sys.exit(1)
