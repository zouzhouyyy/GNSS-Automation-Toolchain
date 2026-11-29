# -*- coding: utf-8 -*-
"""
批量补齐老旧 GREAT_PPP_*_GPS_IGS.xml 缺失的配置段。

背景：
  早期「数据获取助手」生成的 GPS_IGS 模板只有 <gps> 一个系统段，且 process
  段缺 sig_init_vel/gal/glo/bds/vion、filter 段缺 rndwk_glo/gal/bds。
  GREAT-PVT 读到这种配置会在进入滤波处理阶段时原生崩溃（退出码 0xC0000409），
  日志只停在最后一条 READ 上，完全看不出是配置问题，极难排查。
  本脚本按「能跑通的完整配置」补齐这些段，数据路径/日期等原样保留。

用法：
  python fix_gps_igs_xml.py <目录或xml文件> [<目录或xml文件> ...]
  python fix_gps_igs_xml.py ..\\..\\sample_data        # 扫描整个 sample_data
"""
import os
import sys
import glob

SAT_BLOCKS = """    <glo sigma_C="0.6" sigma_L="0.01">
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
"""

SIG_EXTRA = [
    ("        <sig_init_crd>", "        <sig_init_vel>           10                 </sig_init_vel>\n"),
    ("        <sig_init_amb>", "        <sig_init_gal>           10                 </sig_init_gal>\n"
                              "        <sig_init_glo>           10                 </sig_init_glo>\n"
                              "        <sig_init_bds>           10                 </sig_init_bds>\n"
                              "        <sig_init_vion>          100                </sig_init_vion>\n"),
]

RNDWK_EXTRA = ('        rndwk_glo = "20"\n'
               '        rndwk_gal = "20"\n'
               '        rndwk_bds = "20"\n')


def fix_one(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        txt = f.read()
    orig = txt
    done = []

    # 1) 补 glo/gal/bds/qzs 系统段（插到 </gps> 之后）
    if "<glo " not in txt and "</gps>" in txt:
        txt = txt.replace("</gps>\n", "</gps>\n" + SAT_BLOCKS, 1)
        done.append("系统段(glo/gal/bds/qzs)")

    # 2) 补 process 里缺的 sig_init_*（插到对应锚点行之前，保持顺序）
    for anchor, add in SIG_EXTRA:
        key = add.strip().split(">")[0] + ">"          # 如 <sig_init_vel>
        if key in txt:
            continue
        if anchor in txt:
            txt = txt.replace(anchor, add + anchor, 1)
            done.append(key.strip("<>"))

    # 3) 补 filter 里缺的 rndwk_*
    if "rndwk_glo" not in txt and "rndwk_gps" in txt:
        txt = txt.replace('        rndwk_gps = "20"\n',
                          RNDWK_EXTRA + '        rndwk_gps = "20"\n', 1)
        done.append("rndwk_glo/gal/bds")

    if not done or txt == orig:
        return False, []
    bak = path + ".bak_cfgfix"
    if not os.path.exists(bak):
        with open(bak, "w", encoding="utf-8", errors="replace") as f:
            f.write(orig)
    with open(path, "w", encoding="utf-8", errors="replace", newline="\n") as f:
        f.write(txt)
    return True, done


def main(argv):
    if not argv:
        print(__doc__)
        return 1
    files = []
    for a in argv:
        if os.path.isdir(a):
            files += glob.glob(os.path.join(a, "**", "*.xml"), recursive=True)
        else:
            files += glob.glob(a)
    nfix = 0
    for p in sorted(set(files)):
        ok, done = fix_one(p)
        if ok:
            nfix += 1
            print(f"[修复] {p}\n       补了：{', '.join(done)}")
        else:
            print(f"[跳过] {p}（已是完整配置或无可补项）")
    print(f"\n共修复 {nfix} / {len(set(files))} 个 xml")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
