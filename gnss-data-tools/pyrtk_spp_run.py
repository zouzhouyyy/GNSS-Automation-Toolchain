# -*- coding: utf-8 -*-
"""
pyrtk_spp_run.py —— 纯 Python 单点定位运行器（命令行封装）
================================================================
把 GREAT-PVT 的「Python 单点定位」引擎（pyrtk_gnss.spp）包成一个小命令行程序，
由 GREAT_PVT启动器.py 用子进程方式调用：
  * 进度/日志实时打到 stdout（启动器会回显到运行日志）；
  * 退出码 0 表示成功，非 0 表示失败；
  * 成功产出 RTKLIB 同格式 .pos，交给 rtklib_plot.py 出图。

关键点：这一套完全不依赖 RTKLIB 的 exe，也不需要联网/下载，
只要本机能跑 Python（且同目录的 pyrtk_gnss.py 在）就能用。
"""
import os
import sys
import argparse

# 让本脚本无论被哪个工作目录调用，都能找到同目录的 pyrtk_gnss.py；
# 同时兼容旧布局（源码/Python分析代码/ 与 GUI启动器/ 分开放置的情况）。
_HERE = os.path.dirname(os.path.abspath(__file__))
_OLD_PYRTK_DIR = os.path.normpath(os.path.join(_HERE, "..", "Python分析代码"))
for _d in (_HERE, _OLD_PYRTK_DIR):
    if os.path.isfile(os.path.join(_d, "pyrtk_gnss.py")) and _d not in sys.path:
        sys.path.insert(0, _d)

import pyrtk_gnss as G  # noqa: E402


def main():
    ap = argparse.ArgumentParser(
        description="纯 Python 单点定位（GREAT-PVT 内置，免下载 RTKLIB）")
    ap.add_argument("--obs", required=True, help="RINEX 观测文件(.obs/.??o/.crx)")
    ap.add_argument("--nav", required=True, help="广播星历(.nav/.??n)")
    ap.add_argument("--sp3", default="", help="SP3 精密星历(可选，给则优先用)")
    ap.add_argument("--out", required=True, help="输出 .pos 路径")
    ap.add_argument("--el", type=float, default=15.0, help="截止高度角(度)")
    ap.add_argument("--iono", choices=["klob", "off"], default="klob",
                    help="电离层改正：klob=Klobuchar，off=关闭")
    ap.add_argument("--trop", action="store_true", help="开启 Saastamoinen 对流层改正")
    ap.add_argument("--maxepoch", type=int, default=0,
                    help="最多解算历元数(0=全部)")
    args = ap.parse_args()

    def log(s):
        print("[pyrtk] " + s, flush=True)

    def prog(n):
        print("epoch %d" % n, flush=True)

    log("加载观测文件：%s" % args.obs)
    log("加载星历文件：%s" % args.nav)
    if args.sp3:
        log("使用 SP3 精密星历：%s" % args.sp3)
    log("参数：el_min=%.1f  电离层=%s  对流层=%s"
        % (args.el, "Klobuchar" if args.iono == "klob" else "关闭",
           "开" if args.trop else "关"))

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
        print("[pyrtk] 没有解出任何历元，请检查观测/星历是否匹配、截止高度角是否过高。",
              flush=True)
        return 1
    print("DONE epochs=%d" % n, flush=True)
    print("POS=%s" % os.path.abspath(args.out), flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        print("[pyrtk] 运行失败：%s" % e, flush=True)
        sys.exit(1)
