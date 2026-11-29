# -*- coding: utf-8 -*-
r"""
GREAT-PVT 简易 GUI 启动器
================================================================
把命令行版的 GREAT-PVT 包成一个能点能看的窗口程序。

能做什么：
  0. 【数据下载】内置一个"数据下载"标签页：填 测站/年/年积日，
     自动到 BKG 镜像检索并下载 观测+导航+IGS最终产品(SP3/CLK)，
     Hatanaka 解压、按 GREAT 期望命名、整理目录、生成 xml。
     下完点"用这份数据解算"自动回填并跳回解算页。
  1. 选主程序、选数据目录、下拉挑配置方案（自动扫描 xml 目录）
  2. 一键"开始解算"，日志实时滚动显示（不用盯着黑窗口）
  3. 显示耗时、退出码；失败且无输出时会提示"可能是运行库缺失"
  4. 解算完一键打开结果目录、一键跑分析出图

界面规范（按 7 条 UI 基础技巧做的）：
  · 统一间距：全窗口只用 SP 里那几档间距，节奏一致
  · 权重区分：标题 15pt 粗体 > 卡片标题 10pt 粗体 > 正文 9pt
  · 主次操作：主按钮（开始解算 / 下载并整理）实心蓝大按钮，
              次要操作白底描边，工具操作幽灵按钮
  · 圆角嵌套：卡片圆角 14，按钮圆角 8/9，内外协调
  · 柔和阴影：双层浅色圆角矩形叠出自然投影，干净不脏
  · 突出内容：状态栏彩点、站名建档状态彩色提示

重要：GREAT-PVT 必须在"数据目录"里运行，因为配置里的 obs\ gnss\ result\
      都是相对路径。本程序会自动把工作目录切到数据目录，你不用管。

运行：双击同目录的"启动 GREAT-PVT.bat"，或命令行 python GREAT_PVT启动器.py
"""

import os
import sys
import time
import re
import json
import glob
import queue
import threading
import subprocess
import datetime as dt
import webbrowser
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, filedialog, messagebox, scrolledtext

# 结果预览需要把 PNG 缩略图读进 GUI。优先用 Pillow（能缩放），
# 没有就退回 Tk 原生 PhotoImage（Tk 8.6 已支持 PNG，只是不能缩放）。
try:
    from PIL import Image, ImageTk
    _HAVE_PIL = True
except Exception:
    Image = ImageTk = None
    _HAVE_PIL = False

# 数据获取助手：网上检索 + 程序自动下载 GNSS 数据（BKG 镜像）
try:
    import 数据获取助手 as fetcher
except Exception:
    fetcher = None

# RTKLIB 封装：把高须知宏的 RTKLIB（纯 C）命令行程序用子进程驱动
try:
    import rtklib_tools as rtk
except Exception:
    rtk = None


def get_base_dir():
    """
    软件根目录 = 本脚本所在目录(源码/GUI启动器)往上两级。
    打包成 exe 后（sys.frozen）__file__ 不可靠，改成从 exe 所在目录逐级往上找
    含『源码』或『sample_data』的那一层，这样 exe 放在包里任意深度都能认出根目录。
    """
    if getattr(sys, "frozen", False):
        d = os.path.dirname(os.path.abspath(sys.executable))
        for _ in range(6):
            if os.path.isdir(os.path.join(d, "源码")) or os.path.isdir(os.path.join(d, "sample_data")):
                return d
            nd = os.path.dirname(d)
            if nd == d:
                break
            d = nd
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


BASE = get_base_dir()
DEFAULT_EXE = os.path.join(BASE, "bin", "Windows", "GREAT_PVT.exe")
DEFAULT_DATA = os.path.join(BASE, "sample_data")
CPP_ANALYZER = os.path.join(BASE, "源码", "C++分析代码", "ppp_analysis.exe")
PY_ANALYZER = os.path.join(BASE, "源码", "Python分析代码", "ppp_analysis.py")
RTK_PLOT = os.path.join(BASE, "源码", "Python分析代码", "rtklib_plot.py")
# 纯 Python 单点定位运行器（免下载 RTKLIB）：复用 pyrtk_gnss.spp()
PYRTK_SPP_RUN = os.path.join(BASE, "源码", "GUI启动器", "pyrtk_spp_run.py")
PYRTK_GNSS = os.path.join(BASE, "源码", "Python分析代码", "pyrtk_gnss.py")
# 卫星高度角/方位角计算核心（纯 Python：星历 + 测站坐标 → 方位角/高度角/CSV/天空图）
SAT_AZEL = os.path.join(BASE, "源码", "Python分析代码", "sat_azel.py")
# Anubis 数据质量检测核心（配置生成 + 调 Anubis.exe + xtr 解析 + 质量图）
ANUBIS_QC = os.path.join(BASE, "源码", "Python分析代码", "anubis_qc.py")
# 质量总结生成器（解析 xtr → 自动写一段中文总结 + 提醒 → 自包含 HTML）
QC_SUMMARY = os.path.join(BASE, "源码", "Python分析代码", "qc_summary.py")
# 批量质量检测（多文件并行 + 对比报告；同进程 import 调用，冻结 exe 也无需 Python）
BATCH_QC = os.path.join(BASE, "源码", "Python分析代码", "batch_qc.py")
# 数据获取（BKG 检索/下载/解压；批量下载按钮同进程 import 调用）
DATA_FETCH = os.path.join(BASE, "源码", "Python分析代码", "data_fetch.py")
# Anubis.exe 的候选位置（探测到第一个存在的生效）
ANUBIS_EXE_CANDIDATES = [
    os.path.join(BASE, "bin", "Anubis", "Anubis.exe"),
    os.path.join(BASE, "Anubis.exe"),
    os.path.join(BASE, "bin", "Anubis.exe"),
]


def find_anubis_exe_local(candidates):
    """返回第一个实际存在的 Anubis.exe 路径；都没有返回 None。"""
    for p in candidates:
        if p and os.path.isfile(p):
            return p
    return None
OUT_DIR = os.path.join(BASE, "分析结果")

# rnx2rtkp 的定位模式（对应命令行 -p 的数字码）
# 重要：rnx2rtkp 的内置默认模式并不是单点定位，不给 -p 也不给配置文件时，
# 它会按需要基准站的相对定位模式处理，最终报
# "no average of base station position / station pos computation" 而解不出结果。
# 所以没选配置文件时一定要显式带上 -p。
RTK_MODES = [
    "单点定位 single（广播星历即可）",
    "差分 DGPS（需基准站）",
    "动态 kinematic（需基准站）",
    "静态 static（需基准站）",
    "动基线 moving-base（需基准站）",
    "固定 fixed（需基准站）",
    "PPP 动态 ppp-kine（需 .sp3/.clk）",
    "PPP 静态 ppp-static（需 .sp3/.clk）",
    "PPP 固定 ppp-fixed（需 .sp3/.clk）",
]
RTK_MODE_CODE = {name: str(i) for i, name in enumerate(RTK_MODES)}

# 结果预览缩略图的统一盒子尺寸（图片在盒内等比缩放、居中，保证网格整齐）
PREVIEW_TW = 360   # 盒宽 px
PREVIEW_TH = 240   # 盒高 px

# 设置记忆文件：下次打开自动恢复上次填的路径 / 站名 / 窗口大小
SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "launcher_settings.json")

# 候选 Python 解释器（用于 Python 画图功能），按优先级排列
PY_CANDIDATES = [
    os.path.join(os.path.expanduser("~"), "AppData", "Local", "Programs",
                 "Python", "Python313", "python.exe"),
    os.path.join(os.path.expanduser("~"), ".workbuddy", "binaries", "python",
                 "envs", "default", "Scripts", "python.exe"),
    "python",
]

# 出图可选项（key 必须与 ppp_analysis.py 的 PLOT_CATALOG 对应）。
# 默认只勾核心几项，避免一次吐出十几张图。
PLOT_OPTIONS = [
    ("enu",      "ENU 误差时序(折线)", True),
    ("scatter",  "ENU 散点分布",       True),
    ("report",   "精度统计报告",       True),
    ("csv",      "ENU 数据 CSV",       False),
    ("nsat",     "卫星数时序",         False),
    ("dop",      "卫星数+PDOP(DOPS)", False),
    ("conv",     "三维收敛曲线",       False),
    ("amb",      "模糊度状态",         False),
    ("ratio",    "固定 Ratio",         False),
    ("sigma0",   "sigma0 变化",        False),
    ("horiz",    "水平误差分布",       False),
    ("frms",     "形式精度收敛",       False),
    ("bar",      "各站对比柱状图",     False),
    ("external", "外符合精度",         False),
    ("dual",     "双解叠加对比",       False),
    ("json",     "统计 JSON",          False),
]


# ---------------------------------------------------------------------------
# 视觉风格：浅色现代风。配色统一在这里改，改一处全窗口生效。
# ---------------------------------------------------------------------------
COLORS = {
    "bg":        "#F4F6F9",   # 窗口底色
    "card":      "#FFFFFF",   # 卡片 / 输入区
    "border":    "#E3E8EF",   # 描边
    "shadow1":   "#E7ECF3",   # 阴影外层（深一档）
    "shadow2":   "#EFF2F7",   # 阴影内层（浅一档）
    "primary":   "#2563EB",   # 主色（蓝）
    "primary_d": "#1E40AF",   # 主色深（按下/渐变底）
    "primary_l": "#EFF6FF",   # 主色浅底（悬停）
    "text":      "#1F2937",   # 正文
    "muted":     "#6B7280",   # 次要文字
    "ok":        "#16A34A",
    "ok_l":      "#F0FDF4",
    "ok_b":      "#86EFAC",
    "ok_d":      "#15803D",
    "warn":      "#D97706",
    "err":       "#DC2626",
    "err_l":     "#FEF2F2",
    "err_b":     "#FCA5A5",
}
FONT = "Microsoft YaHei UI"

# 间距规范：全窗口只用这几档，保证排版节奏一致（UI 技巧 6）
SP = {"xs": 4, "s": 8, "m": 12, "l": 16, "xl": 24}


def mix(c1, c2, t):
    """两个 #RRGGBB 颜色线性插值（用于标题栏渐变）"""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02X%02X%02X" % tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def rr(cv, x1, y1, x2, y2, r, **kw):
    """圆角矩形（tkinter 没有原生的，用平滑多边形画）"""
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    kw.setdefault("tags", "deco")
    return cv.create_polygon(pts, smooth=True, **kw)


class Card(tk.Frame):
    """圆角卡片 + 双层柔和阴影。用法：card.inner 里正常 pack/grid。

    注意：圆角背景是用一张 place 铺满的装饰画布画的（不参与布局），
    内容层 inner 是普通 Frame，所以卡片能像普通控件一样被 grid/pack 拉伸，
    窗口变小也不会把内容挤没。
    """

    def __init__(self, master, title=None):
        super().__init__(master, bg=COLORS["bg"])
        self.cv = tk.Canvas(self, bg=COLORS["bg"], highlightthickness=0, bd=0)
        self.cv.place(x=0, y=0, relwidth=1, relheight=1)   # 只画背景，不占位
        self.inner = tk.Frame(self, bg=COLORS["card"])
        self.inner.pack(fill="both", expand=True)
        if title:
            tk.Label(self.inner, text=title, bg=COLORS["card"], fg=COLORS["text"],
                     font=(FONT, 10, "bold")).pack(
                anchor="w", padx=SP["l"], pady=(SP["m"] - 2, SP["xs"]))
        self.bind("<Configure>", self._paint)

    def _paint(self, event=None):
        cv = self.cv
        w, h = self.winfo_width(), self.winfo_height()
        if w < 40 or h < 40:
            return
        cv.config(width=w, height=h)
        cv.delete("deco")
        # 柔和阴影：两层圆角矩形错位叠加，干净不脏（UI 技巧 5）
        rr(cv, 8, 6, w - 4, h - 1, 14, fill=COLORS["shadow1"], outline="")
        rr(cv, 6, 4, w - 6, h - 2, 14, fill=COLORS["shadow2"], outline="")
        rr(cv, 5, 2, w - 7, h - 5, 14, fill=COLORS["card"], outline=COLORS["border"])


class CCheck(tk.Canvas):
    """扁平风勾选框。

    为什么不用 ttk.Checkbutton：程序用的 clam 主题，选中时画的是"叉"，
    视觉上像"出错"，这里自绘成 蓝底白色 ✓，符合"勾选=勾号"的直觉。
    用法和 Checkbutton 一样：CCheck(parent, text="标签", variable=BooleanVar)
    """

    BOX = 15    # 方框边长
    ROW = 22    # 行高

    def __init__(self, master, text, variable, command=None):
        super().__init__(master, bg=COLORS["card"], highlightthickness=0,
                         bd=0, cursor="hand2")
        self._text, self._var, self._cmd = text, variable, command
        self._hover = False
        # 宽度只在构造时算一次并固定住：若在 _paint 里按 winfo_reqwidth()
        # 动态改宽，控件刚创建未显示时量到的宽度偏小，点一下重画一次就
        # 变宽一点，grid 列宽跟着变，整排勾选框会往右"游走"。
        f = tkfont.Font(family=FONT, size=9)
        self._fixed_w = 2 + self.BOX + 8 + int(f.measure(text)) + 6
        self.configure(width=self._fixed_w, height=self.ROW)
        self.bind("<Button-1>", lambda e: self.toggle())
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        variable.trace_add("write", lambda *a: self._paint())
        self._paint()

    def _set_hover(self, h):
        self._hover = h
        self._paint()

    def toggle(self):
        self._var.set(not self._var.get())
        if self._cmd:
            self._cmd()

    def _paint(self):
        self.delete("all")
        b, h = self.BOX, self.ROW
        on = bool(self._var.get())
        x0, y0 = 2, (h - b) // 2
        if on:
            rr(self, x0, y0, x0 + b, y0 + b, 4,
               fill=COLORS["primary"], outline="")
            # 白色对勾（三点折线，圆头更顺眼）
            cx, cy = x0 + b / 2.0, y0 + b / 2.0
            self.create_line(cx - 3.5, cy + 0.5, cx - 1, cy + 3,
                             fill="#FFFFFF", width=2,
                             joinstyle=tk.ROUND, capstyle=tk.ROUND)
            self.create_line(cx - 1, cy + 3, cx + 4, cy - 3,
                             fill="#FFFFFF", width=2,
                             joinstyle=tk.ROUND, capstyle=tk.ROUND)
        else:
            rr(self, x0, y0, x0 + b, y0 + b, 4,
               fill="#F1F5F9" if self._hover else COLORS["card"],
               outline=COLORS["primary"] if self._hover else COLORS["border"])
        fg = COLORS["primary"] if on else COLORS["text"]
        self.create_text(x0 + b + 8, h / 2, anchor="w", text=self._text,
                         font=(FONT, 9), fill=fg)
        # 宽度固定（见 __init__），重画不改尺寸，布局不会移动


class RButton(tk.Canvas):
    """圆角按钮，带悬停/按下/禁用三态。

    kind：primary 实心蓝（主操作，UI 技巧 3）| secondary 白底描边（次操作）
          danger 红（停止）| success 浅绿描边（正向引导）| ghost 幽灵（工具操作）
    """

    KINDS = {
        "primary": dict(bg="primary", fg="#FFFFFF", border="primary",
                        hbg="primary_d", hfg="#FFFFFF", hborder="primary_d",
                        dbg="#93C5FD", dfg="#FFFFFF", dborder="#93C5FD",
                        fsize=10, fw="bold", px=22, py=9, r=9),
        "secondary": dict(bg="card", fg="text", border="border",
                          hbg="primary_l", hfg="primary", hborder="primary",
                          dbg="#F3F4F6", dfg="#9CA3AF", dborder="border",
                          fsize=9, fw="normal", px=14, py=6, r=8),
        "danger": dict(bg="card", fg="err", border="err_b",
                       hbg="err_l", hfg="err", hborder="err",
                       dbg="#F3F4F6", dfg="#9CA3AF", dborder="border",
                       fsize=9, fw="bold", px=14, py=6, r=8),
        "success": dict(bg="ok_l", fg="ok_d", border="ok_b",
                        hbg="#DCFCE7", hfg="ok_d", hborder="ok",
                        dbg="#F3F4F6", dfg="#9CA3AF", dborder="border",
                        fsize=9, fw="bold", px=14, py=6, r=8),
        "ghost": dict(bg="card", fg="muted", border="card",
                      hbg="primary_l", hfg="primary", hborder="primary_l",
                      dbg="card", dfg="#C4CAD4", dborder="card",
                      fsize=9, fw="normal", px=12, py=6, r=8),
    }

    def __init__(self, master, text, command=None, kind="secondary", state=tk.NORMAL):
        spec = dict(self.KINDS[kind])
        self.spec, self.text, self.command = spec, text, command
        self._state = tk.NORMAL
        try:
            pbg = master.cget("bg")
        except Exception:
            pbg = COLORS["card"]
        self.font = tkfont.Font(family=FONT, size=spec["fsize"],
                                weight="bold" if spec["fw"] == "bold" else "normal")
        w = self.font.measure(text) + spec["px"] * 2 + 2
        h = self.font.metrics("linespace") + spec["py"] * 2 + 2
        self._bw, self._bh = w, h
        super().__init__(master, width=w, height=h, bg=pbg,
                         highlightthickness=0, bd=0, cursor="hand2")
        if state == tk.DISABLED:
            self._apply_state(state)
        else:
            self._paint("bg", "fg", "border")
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<Button-1>", self._click)

    # ---- 绘制 ----
    def _paint(self, *keys):
        s = self.spec
        # spec 里存的可能是 COLORS 键名，也可能是字面色值，两种都认
        bg, fg, bd = (COLORS.get(s[k], s[k]) for k in keys)
        self.delete("all")
        rr(self, 1, 1, self._bw - 2, self._bh - 2, s["r"], fill=bg, outline=bd)
        self.create_text(self._bw / 2, self._bh / 2, text=self.text,
                         font=self.font, fill=fg)

    # ---- 交互三态 ----
    def _enter(self, e=None):
        if self._state == tk.NORMAL:
            self._paint("hbg", "hfg", "hborder")

    def _leave(self, e=None):
        if self._state == tk.NORMAL:
            self._paint("bg", "fg", "border")

    def _click(self, e=None):
        if self._state == tk.NORMAL and self.command:
            self.command()

    # ---- 兼容老代码：btn.config(state=...) ----
    def config(self, **kw):
        if "state" in kw:
            self._apply_state(kw.pop("state"))
        if kw:
            super().config(**kw)

    def _apply_state(self, state):
        self._state = state
        if state == tk.DISABLED:
            super().config(cursor="arrow")
            self._paint("dbg", "dfg", "dborder")
        else:
            super().config(cursor="hand2")
            self._paint("bg", "fg", "border")


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("GREAT-PVT 启动器")
        self.root.geometry("1020x700")
        self.root.minsize(880, 600)
        self.root.configure(bg=COLORS["bg"])
        self._setup_style()
        self.settings = self._load_settings()

        self.q = queue.Queue()
        self.dq = queue.Queue()
        self.proc = None
        self.worker = None
        self.running = False
        self.start_ts = None
        self.line_count = 0
        self.data_busy = False
        self.last_fetched = None
        self.multi_stop = False        # 批量下载的中止标志

        # 结果预览：出图时除了存到文件夹，也在程序里实时显示缩略图
        self.preview_q = queue.Queue()    # 子进程日志里解析出的图片路径
        self._preview_paths = []         # 已显示的图片路径（去重、保序）
        self._preview_imgs = []          # 保活 PhotoImage 引用，避免被 GC
        self._preview_pending = False    # 当前是否在一次出图任务中
        self.preview_tab = None          # 预览页句柄（构建时赋值）
        self._preview_baseline = set()   # 出图开始时的目录快照，用于只显示本次新图
        self._png_re = re.compile(r'[^\s"\'<>]*\.(?:png|jpe?g)', re.IGNORECASE)

        self.exe_var = tk.StringVar()
        self.data_var = tk.StringVar()
        self.cfg_var = tk.StringVar()
        self.enc_var = tk.StringVar(value="utf-8")
        self.status_var = tk.StringVar(value="就绪")
        self.status_var.trace_add("write", self._status_watch)

        # 便利开关：解算完自动出图、日志自动滚屏
        self.auto_plot = tk.BooleanVar(value=self.settings.get("auto_plot", True))
        self.auto_scroll = tk.BooleanVar(value=self.settings.get("auto_scroll", True))
        # 精简刷屏日志：默认开。GREAT 解算期 93% 的行是每历元每卫星的剔除信息，
        # 不过滤的话日志控件会被几十万行拖死（表现为"Python 未响应"）。
        self.log_terse = tk.BooleanVar(value=self.settings.get("log_terse", True))

        # 出图可选项：每个产物一个开关，默认只勾核心几项（见 PLOT_OPTIONS）
        self.plot_sel = {k: tk.BooleanVar(value=dflt)
                         for k, _, dflt in PLOT_OPTIONS}

        # 日志全屏窗口（"run" 解算日志 / "dl" 下载日志），同时只开一个
        self._log_zoom = {"run": None, "dl": None}
        self._zoom_font = 11        # 全屏日志字号（可 A-/A+ 调）
        # 下载进度：本次要下的文件数 / 已完成数（从日志里抓）
        self._dl_total = 0
        self._dl_done = 0

        # 数据下载页变量
        self.st_var = tk.StringVar(value="AAER")
        self.yr_var = tk.StringVar(value="2025")
        self.doy_var = tk.StringVar(value="081")
        self.doy2_var = tk.StringVar(value="081")     # 批量下载的结束年积日
        self.multi_day = tk.BooleanVar(value=False)
        self.out_var = tk.StringVar(value=os.path.join(BASE, "sample_data"))
        # 精密产品源（决定能不能固定）：
        #   cod → BKG 自动下载 CODE 多系统 SP3+CLK+OSB，固定率约三成
        #   wum → 用本地归档的 WUM MGEX 最终产品，固定率约 98%（本地没有会自动退回 cod）
        #   igs → 只下 IGS 最终产品（纯 GPS），只能浮点解，固定率恒 0
        self.prod_src = tk.StringVar(value="cod  CODE 多系统（固定率约 30%）")
        # 下载镜像（决定"从哪个站扒数据"）：
        #   bkg → 德国 BKG 官方 FTP/HTTP，权威但对导航电文批量下载限流
        #   whu → 武汉大学 IGS 数据中心（国内镜像），不限流；导航/观测/IGS 最终产品都有
        #        注意武大镜像只提供 IGS 最终产品（纯 GPS），固定解仍建议用 BKG 的 cod 源
        self.mirror_src = tk.StringVar(value="bkg  BKG 官方（默认，导航有限流）")

        # 站名清单（685 站）+ 已建档站集合（加载失败也不影响主窗口）
        try:
            self.all_stations, self.archived = fetcher.load_stations_list()
        except Exception:
            self.all_stations, self.archived = ["AAER", "BJFS", "GODN", "HARB"], set()
        self.archived_only = tk.BooleanVar(value=False)

        # RTKLIB 工具页状态：bin 目录、是否演示模式、rnx2rtkp 跑完后待出图的 .pos
        self.rtk_var = tk.StringVar(value=self.settings.get("rtkbin", ""))
        self.rtk_demo = tk.BooleanVar(value=False)
        self._rtk_plot_target = None          # rnx2rtkp 成功后要拿这个 .pos 去出图
        self.rtk_status = tk.StringVar(value="未检测")
        self.rtk_run_btn = None               # 后处理定位的"开始"按钮（探测后启用）
        self.rtk_conv_btn = None
        self.rtk_str_btn = None

        self._build_ui()
        self._load_defaults()
        self._pump()

        # 记忆：窗口大小 + 上次停在哪一页
        if self.settings.get("geometry"):
            try:
                self.root.geometry(self.settings["geometry"])
            except Exception:
                pass
        try:
            self.nb.select(int(self.settings.get("tab", 0)))
        except Exception:
            pass
        # 关窗口前保存设置
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        # 快捷键：F5 解算 / Esc 停止 / Ctrl+L 清空日志 / Ctrl+S 导出日志
        self.root.bind("<F5>", lambda e: self.run_pvt())
        self.root.bind("<Escape>", lambda e: self.stop())
        self.root.bind("<Control-l>", lambda e: self.clear_log())
        self.root.bind("<Control-s>", lambda e: self.export_log())

        # 标题栏右侧 / 状态栏右侧的补充信息
        if fetcher is None:
            self.head.itemconfigure(self.head_hint,
                                    text="⚠ 数据获取助手未加载，下载功能不可用")
        else:
            self.head.itemconfigure(
                self.head_hint,
                text=f"BKG 站名 {len(self.all_stations)} 个 · 已建档 {len(self.archived)} 个")
        self.bar_right.configure(text=BASE)

    # ---------- 界面 ----------
    def _setup_style(self):
        """统一配置 ttk 控件外观。改配色只动上面的 COLORS 即可。"""
        c = COLORS
        st = ttk.Style()
        try:
            st.theme_use("clam")
        except Exception:
            pass

        st.configure(".", background=c["bg"], foreground=c["text"],
                     fieldbackground=c["card"], bordercolor=c["border"],
                     font=(FONT, 9))
        st.configure("TFrame", background=c["bg"])
        st.configure("TLabel", background=c["bg"], foreground=c["text"])

        # 标签页：白底选中态 + 主色字（权重区分：选中页名字更大更醒目）
        st.configure("TNotebook", background=c["bg"], borderwidth=0,
                     tabmargins=(SP["l"], SP["m"], SP["l"], 0))
        st.configure("TNotebook.Tab", padding=(22, 10), font=(FONT, 10),
                     background="#E9EEF5", foreground=c["muted"], borderwidth=0)
        st.map("TNotebook.Tab",
               background=[("selected", c["card"])],
               foreground=[("selected", c["primary"])])

        # 输入框
        st.configure("TEntry", padding=(SP["s"], 6), relief="flat", borderwidth=1,
                     bordercolor=c["border"], lightcolor=c["card"])
        st.map("TEntry", bordercolor=[("focus", c["primary"])])
        st.configure("TCombobox", padding=(7, 5), relief="flat", borderwidth=1,
                     bordercolor=c["border"], fieldbackground=c["card"],
                     background=c["card"])
        st.map("TCombobox", bordercolor=[("focus", c["primary"])])
        st.configure("TCheckbutton", background=c["card"], foreground=c["text"])
        st.map("TCheckbutton", background=[("active", c["card"])])

        # 下拉列表弹层也用同一套浅色
        root = st.master
        root.option_add("*TCombobox*Listbox.background", c["card"])
        root.option_add("*TCombobox*Listbox.foreground", c["text"])
        root.option_add("*TCombobox*Listbox.selectBackground", c["primary_l"])
        root.option_add("*TCombobox*Listbox.selectForeground", c["primary_d"])

    def _build_ui(self):
        c = COLORS
        # ---- 顶部标题栏（渐变 + 大标题，拉开与正文的权重对比）----
        self.head = tk.Canvas(self.root, height=64, highlightthickness=0, bd=0,
                              bg=c["primary"])
        self.head.pack(fill=tk.X, side=tk.TOP)
        self.head.bind("<Configure>", self._paint_header)
        self.head.create_text(20, 22, anchor="w", text="GREAT-PVT 启动器",
                              font=(FONT, 15, "bold"), fill="#FFFFFF")
        self.head.create_text(20, 44, anchor="w",
                              text="GNSS PPP 数据处理 · 自动化可视化工具",
                              font=(FONT, 9), fill="#BFDBFE")
        self.head_hint = self.head.create_text(0, 32, anchor="e", text="",
                                               font=(FONT, 9), fill="#BFDBFE")

        # ---- 底部状态栏（必须先于 Notebook 打包，否则被 expand 挤成 0 高）----
        bar = tk.Frame(self.root, bg=c["card"], height=32)
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        bar.pack_propagate(False)
        tk.Frame(bar, bg=c["border"], height=1).pack(fill=tk.X, side=tk.TOP)
        self.dot = tk.Canvas(bar, width=10, height=10, bg=c["card"],
                             highlightthickness=0)
        self.dot.pack(side=tk.LEFT, padx=(SP["l"], 6), pady=4)
        self.dot_circle = rr(self.dot, 1, 1, 9, 9, 4, fill="#9CA3AF", outline="")
        ttk.Label(bar, textvariable=self.status_var, background=c["card"],
                  foreground=c["text"], font=(FONT, 9),
                  padding=(0, 6)).pack(side=tk.LEFT)
        # 进度：右侧「百分比文字 + 确定进度条」+ 不确定滚动条（无法算进度时用）
        self.dbar_txt = tk.Label(bar, text="", bg=c["card"], fg=c["muted"],
                                 font=(FONT, 8), width=18, anchor="e")
        self.dbar_txt.pack(side=tk.RIGHT)
        self.dbar = ttk.Progressbar(bar, mode="determinate", length=180,
                                    maximum=100, value=0)
        self.dbar.pack(side=tk.RIGHT, padx=(0, SP["s"]))
        self.pbar = ttk.Progressbar(bar, mode="indeterminate", length=60)
        self.pbar.pack(side=tk.RIGHT, padx=(0, SP["s"]))
        self.bar_right = tk.Label(bar, text="", bg=c["card"], fg=c["muted"],
                                  font=(FONT, 8))
        self.bar_right.pack(side=tk.RIGHT, padx=SP["l"])

        # ---- 主体标签页 ----
        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill=tk.BOTH, expand=True)
        self._build_solve_tab()
        self._build_fetch_tab()
        self._build_preview_tab()
        self._build_rtklib_tab()
        self._build_help_tab()

    def _paint_header(self, event=None):
        cv = self.head
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 10 or h < 10:
            return
        cv.delete("grad")
        for i in range(h):
            cv.create_line(0, i, w, i, fill=mix("#2563EB", "#1E40AF", i / max(h - 1, 1)),
                           tags="grad")
        cv.tag_lower("grad")
        cv.coords(self.head_hint, w - 20, 32)

    # ---- 解算页 ----
    def _build_solve_tab(self):
        frm = tk.Frame(self.nb, bg=COLORS["bg"])
        self.nb.add(frm, text="  PPP 解算  ")
        frm.columnconfigure(0, weight=1)
        frm.rowconfigure(3, weight=1, minsize=90)   # 日志区跟着窗口拉伸，但留最小高度

        def lab(parent, t):
            return tk.Label(parent, text=t, bg=COLORS["card"], fg=COLORS["muted"],
                            font=(FONT, 9))

        # 卡片 1：解算配置（标签统一右对齐，文本对齐规范）
        cfg = Card(frm, "解算配置")
        cfg.grid(row=0, column=0, sticky="ew", padx=SP["l"], pady=(SP["m"], 0))
        inner = tk.Frame(cfg.inner, bg=COLORS["card"])
        inner.pack(fill=tk.X, padx=SP["l"], pady=(0, SP["m"] + 2))
        inner.columnconfigure(1, weight=1)
        for r, (name, var, cmd) in enumerate([
                ("主程序", self.exe_var, self.pick_exe),
                ("数据目录", self.data_var, self.pick_data)]):
            lab(inner, name).grid(row=r, column=0, sticky="e",
                                  padx=(0, SP["m"]), pady=(SP["s"], 0))
            ttk.Entry(inner, textvariable=var).grid(row=r, column=1, sticky="ew",
                                                    padx=(0, SP["s"]), pady=(SP["s"], 0))
            RButton(inner, "浏览…", cmd).grid(row=r, column=2, pady=(SP["s"], 0))
        lab(inner, "配置方案").grid(row=2, column=0, sticky="e",
                                    padx=(0, SP["m"]), pady=SP["s"])
        self.cmb = ttk.Combobox(inner, textvariable=self.cfg_var, state="readonly")
        self.cmb.grid(row=2, column=1, sticky="ew", padx=(0, SP["s"]), pady=SP["s"])
        cfg_btns = tk.Frame(inner, bg=COLORS["card"])
        cfg_btns.grid(row=2, column=2, pady=SP["s"])
        RButton(cfg_btns, "参数面板", self.open_param_panel, kind="primary").pack(side=tk.LEFT)
        RButton(cfg_btns, "编辑配置", self.edit_cfg).pack(side=tk.LEFT, padx=(SP["s"], 0))
        RButton(cfg_btns, "刷新列表", self.refresh_cfg).pack(side=tk.LEFT, padx=(SP["s"], 0))

        # 卡片 2：操作（主按钮大而醒目，次要/工具操作弱化，主次分明）
        ops = Card(frm, "操作")
        ops.grid(row=1, column=0, sticky="ew", padx=SP["l"], pady=SP["m"])
        bar1 = tk.Frame(ops.inner, bg=COLORS["card"])
        bar1.pack(fill=tk.X, padx=SP["l"])
        self.btn_run = RButton(bar1, "▶  开始解算", self.run_pvt, kind="primary")
        self.btn_run.pack(side=tk.LEFT, padx=(0, SP["s"]))
        self.btn_stop = RButton(bar1, "■  停止", self.stop, kind="danger",
                                state=tk.DISABLED)
        self.btn_stop.pack(side=tk.LEFT)
        tk.Frame(bar1, bg=COLORS["border"], width=1, height=26
                 ).pack(side=tk.LEFT, fill=tk.Y, padx=SP["m"], pady=3)
        RButton(bar1, "清空日志", self.clear_log, kind="ghost").pack(side=tk.LEFT)
        RButton(bar1, "导出日志", self.export_log, kind="ghost").pack(side=tk.LEFT, padx=(SP["s"], 0))

        enc_wrap = tk.Frame(bar1, bg=COLORS["card"])
        enc_wrap.pack(side=tk.RIGHT)
        tk.Label(enc_wrap, text="日志编码", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Combobox(enc_wrap, textvariable=self.enc_var, values=["utf-8", "gbk"],
                     width=7, state="readonly").pack(side=tk.LEFT)

        # 实时命令预览：上面三项任一改动立即同步，避免和日志里的历史命令混淆
        self.cmd_prev = tk.Label(ops.inner, text="", bg=COLORS["card"],
                                 fg=COLORS["muted"], font=(FONT, 8),
                                 anchor="w", justify=tk.LEFT, wraplength=980)
        self.cmd_prev.pack(fill=tk.X, padx=SP["l"], pady=(2, 0))
        for _v in (self.exe_var, self.data_var, self.cfg_var):
            _v.trace_add("write", self._update_cmd_preview)
        self._update_cmd_preview()

        bar2 = tk.Frame(ops.inner, bg=COLORS["card"])
        bar2.pack(fill=tk.X, padx=SP["l"], pady=(SP["s"], SP["m"]))
        bar3 = tk.Frame(ops.inner, bg=COLORS["card"])
        bar3.pack(fill=tk.X, padx=SP["l"], pady=(0, SP["m"]))
        CCheck(bar3, text="解算完成后自动出图", variable=self.auto_plot
               ).pack(side=tk.LEFT)
        CCheck(bar3, text="日志自动滚屏", variable=self.auto_scroll
               ).pack(side=tk.LEFT, padx=(SP["m"], 0))
        CCheck(bar3, text="精简刷屏日志", variable=self.log_terse
               ).pack(side=tk.LEFT, padx=(SP["m"], 0))
        tk.Label(bar3, text="F5 解算 · Esc 停止 · Ctrl+L 清空 · Ctrl+S 导出",
                 bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 8)).pack(side=tk.RIGHT)
        tk.Label(bar2, text="结果与出图", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 8)).pack(side=tk.LEFT, padx=(0, SP["m"]))
        for text, cmd in [("打开结果目录", self.open_result),
                          ("结果分析 (C++)", self.run_cpp),
                          ("Python 出图", self.run_py),
                          ("批量出图", self.run_py_batch),
                          ("天空图", self.run_skyplot),
                          ("打开分析目录", self.open_analysis),
                          ("打开精度报告", self.open_report)]:
            RButton(bar2, text, cmd).pack(side=tk.LEFT, padx=(0, SP["s"]))

        # 卡片 2.5：出图选项（勾选要生成的图，避免一次吐出十几张）
        pc = Card(frm, "出图选项（勾选要生成的图）")
        pc.grid(row=2, column=0, sticky="ew", padx=SP["l"], pady=(0, SP["m"]))
        tk.Label(pc.inner, text="点『Python 出图 / 批量出图』时只生成下面勾选的图。"
                 "默认只出核心几项，想要过程图/对比图/外符合再自己勾。",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8),
                 wraplength=880, justify=tk.LEFT).pack(
            anchor="w", padx=SP["l"], pady=(SP["s"], SP["xs"]))
        grid = tk.Frame(pc.inner, bg=COLORS["card"])
        grid.pack(fill=tk.X, padx=SP["l"], pady=(SP["xs"], SP["s"]))
        cols = 3
        # 三列等宽：勾选框宽度固定 + 列宽锁定，点选不会引起布局移动
        for c in range(cols):
            grid.columnconfigure(c, weight=1, uniform="plotcol")
        for i, (key, label, _) in enumerate(PLOT_OPTIONS):
            r, c = divmod(i, cols)
            CCheck(grid, text=label, variable=self.plot_sel[key]).grid(
                row=r, column=c, sticky="w", padx=(0, SP["l"]), pady=2)
        btnrow = tk.Frame(pc.inner, bg=COLORS["card"])
        btnrow.pack(anchor="e", padx=SP["l"], pady=(0, SP["s"]))

        def _set_all_plots(v):
            for bv in self.plot_sel.values():
                bv.set(v)
        RButton(btnrow, "全选", lambda: _set_all_plots(True), kind="ghost"
                ).pack(side=tk.RIGHT, padx=(SP["s"], 0))
        RButton(btnrow, "全不选", lambda: _set_all_plots(False), kind="ghost"
                ).pack(side=tk.RIGHT)

        # 卡片 3：运行日志
        logcard = Card(frm, "运行日志")
        logcard.grid(row=3, column=0, sticky="nsew", padx=SP["l"], pady=(0, SP["m"]))
        lbar = tk.Frame(logcard.inner, bg=COLORS["card"])
        lbar.pack(fill=tk.X, padx=SP["l"], pady=(SP["s"], 0))
        RButton(lbar, "⛶  全屏放大", lambda: self._open_log_zoom("run"), kind="ghost"
                ).pack(side=tk.LEFT)
        RButton(lbar, "清空", self.clear_log, kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        RButton(lbar, "导出 txt", self.export_log, kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        self.log = scrolledtext.ScrolledText(
            logcard.inner, height=6, wrap=tk.NONE, font=(FONT, 9), undo=False,
            bg=COLORS["card"], fg=COLORS["text"], insertbackground=COLORS["text"],
            relief="flat", borderwidth=0, highlightthickness=1,
            highlightbackground=COLORS["border"], highlightcolor=COLORS["primary"])
        self.log.pack(fill=tk.BOTH, expand=True,
                      padx=SP["l"], pady=(0, SP["m"] + 4))
        self.log.tag_config("err", foreground=COLORS["err"])
        self.log.tag_config("ok", foreground=COLORS["ok"])
        self.log.tag_config("info", foreground=COLORS["primary"])

        self._say("提示：先确认上面三项（主程序 / 数据目录 / 配置方案），然后点『开始解算』。")
        self._say("本程序会自动把工作目录切到数据目录，因为配置里用的是相对路径。")
        self._say("没有现成数据？切到上面的『数据下载』页，填站名/年/年积日一键获取。")

    # ---- 数据下载页（整合进主窗口，不再弹窗）----
    def _build_fetch_tab(self):
        d = tk.Frame(self.nb, bg=COLORS["bg"])
        self.nb.add(d, text="  数据下载  ")
        d.columnconfigure(0, weight=1)
        d.rowconfigure(2, weight=1, minsize=90)

        # 卡片 1：数据参数
        p1 = Card(d, "数据参数")
        p1.grid(row=0, column=0, sticky="ew", padx=SP["l"], pady=(SP["m"], 0))
        inner = p1.inner

        row = tk.Frame(inner, bg=COLORS["card"])
        row.pack(fill=tk.X, padx=SP["l"], pady=(SP["s"], SP["s"]))
        tk.Label(row, text="测站", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        self.st_cb = ttk.Combobox(row, textvariable=self.st_var, width=10,
                                  values=self.all_stations)
        self.st_cb.pack(side=tk.LEFT, padx=SP["s"])
        self.st_cb.bind("<<ComboboxSelected>>", self._on_station_change)
        self.st_cb.bind("<KeyRelease>", self._on_station_change)
        self.st_tip = tk.Label(row, text="", width=16, bg=COLORS["card"],
                               fg=COLORS["muted"], font=(FONT, 9))
        self.st_tip.pack(side=tk.LEFT)
        CCheck(row, text=f"只看已建档 ({len(self.archived)})",
               variable=self.archived_only,
               command=self._refresh_station_values).pack(
            side=tk.LEFT, padx=(SP["l"], 0))

        row2 = tk.Frame(inner, bg=COLORS["card"])
        row2.pack(fill=tk.X, padx=SP["l"], pady=SP["s"])
        tk.Label(row2, text="年份", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        ttk.Entry(row2, textvariable=self.yr_var, width=8).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(row2, text="年积日 DOY", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 0))
        ttk.Entry(row2, textvariable=self.doy_var, width=8).pack(side=tk.LEFT, padx=SP["s"])
        # 年积日 → 日期，实时显示，省得自己翻日历
        self.date_hint = tk.Label(row2, text="", bg=COLORS["card"],
                                  fg=COLORS["primary"], font=(FONT, 9))
        self.date_hint.pack(side=tk.LEFT, padx=(SP["s"], 0))
        self.yr_var.trace_add("write", self._update_date_hint)
        self.doy_var.trace_add("write", self._update_date_hint)
        # 日期一变就在后台预读这一天的目录，等人点检索时早就热好了
        self._warm_job = None
        self.yr_var.trace_add("write", self._schedule_warm)
        self.doy_var.trace_add("write", self._schedule_warm)

        # 连续下载多天（做重复性实验时一次把几天都拉下来）
        multi = tk.Frame(row2, bg=COLORS["card"])
        multi.pack(side=tk.RIGHT)
        CCheck(multi, text="连续下载多天 至 DOY",
               variable=self.multi_day).pack(side=tk.LEFT)
        ttk.Entry(multi, textvariable=self.doy2_var, width=6).pack(side=tk.LEFT, padx=SP["xs"])
        tk.Label(row2, text="（自动建 <站名>_<年><年积日> 子目录）", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 0))

        # 精密产品源：决定"能不能固定"。igs 只有 GPS，固定率恒 0；cod 是多系统
        # 并有相位偏差，能出固定解（实测固定率约三成、卫星约 17 颗）。
        row_src = tk.Frame(inner, bg=COLORS["card"])
        row_src.pack(fill=tk.X, padx=SP["l"], pady=(0, SP["s"]))
        tk.Label(row_src, text="精密产品源", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        ttk.Combobox(row_src, textvariable=self.prod_src, width=34, state="readonly",
                     values=["cod  CODE 多系统（固定率约 30%）",
                             "wum  本地 WUM 产品（固定率约 98%）",
                             "igs  IGS 最终（纯 GPS，只能浮点解）"]
                     ).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(row_src,
                 text="cod=CODE 多系统自动配对；wum=用本地归档的 WUM（没有会自动退回 cod）",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 9)
                 ).pack(side=tk.LEFT, padx=(SP["s"], 0))

        # 下载镜像：BKG 官方 vs 武大国内镜像。BKG 对导航电文批量下载限流，
        # 抓一串站点数据时直接换武大镜像，省得等重试。
        row_mir = tk.Frame(inner, bg=COLORS["card"])
        row_mir.pack(fill=tk.X, padx=SP["l"], pady=(0, SP["s"]))
        tk.Label(row_mir, text="下载镜像", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        ttk.Combobox(row_mir, textvariable=self.mirror_src, width=34,
                     state="readonly",
                     values=["bkg  BKG 官方（默认，导航有限流）",
                             "whu  武大国内镜像（不限流，IGS 最终产品）"]
                     ).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(row_mir,
                 text="BKG 限流时切武大镜像；武大只有 IGS 最终产品（纯 GPS 浮点解）",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 9)
                 ).pack(side=tk.LEFT, padx=(SP["s"], 0))

        row3 = tk.Frame(inner, bg=COLORS["card"])
        row3.pack(fill=tk.X, padx=SP["l"], pady=(SP["s"], SP["l"] + 4))
        row3.columnconfigure(1, weight=1)
        tk.Label(row3, text="保存到", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).grid(row=0, column=0, sticky="w")
        ttk.Entry(row3, textvariable=self.out_var).grid(row=0, column=1,
                                                        sticky="ew", padx=SP["s"])
        RButton(row3, "浏览…", self._pick_out).grid(row=0, column=2)

        # 卡片 2：操作（① 次要 ② 主按钮，步骤主次分明）
        ops = Card(d, "操作")
        ops.grid(row=1, column=0, sticky="ew", padx=SP["l"], pady=SP["m"])
        bar = tk.Frame(ops.inner, bg=COLORS["card"])
        bar.pack(fill=tk.X, padx=SP["l"], pady=(SP["s"], SP["m"]))
        self.b_search = RButton(bar, "①  检索可用数据", self.do_search_data)
        self.b_search.pack(side=tk.LEFT, padx=(0, SP["s"]))
        self.b_fetch = RButton(bar, "②  下载并整理", self.do_fetch_data, kind="primary")
        self.b_fetch.pack(side=tk.LEFT, padx=(0, SP["s"]))
        self.b_use = RButton(bar, "用这份数据解算 →", self.use_fetched,
                             kind="success", state=tk.DISABLED)
        self.b_use.pack(side=tk.LEFT, padx=(0, SP["s"]))
        self.b_abort = RButton(bar, "中断批量", self.abort_multi, kind="ghost",
                               state=tk.DISABLED)
        self.b_abort.pack(side=tk.RIGHT, padx=(0, SP["s"]))
        RButton(bar, "清空", lambda: self.dlog.delete("1.0", tk.END),
                kind="ghost").pack(side=tk.RIGHT)

        # 卡片 3：下载日志
        lc = Card(d, "下载日志")
        lc.grid(row=2, column=0, sticky="nsew", padx=SP["l"], pady=(0, SP["m"]))
        dlbar = tk.Frame(lc.inner, bg=COLORS["card"])
        dlbar.pack(fill=tk.X, padx=SP["l"], pady=(SP["s"], 0))
        RButton(dlbar, "⛶  全屏放大", lambda: self._open_log_zoom("dl"), kind="ghost"
                ).pack(side=tk.LEFT)
        RButton(dlbar, "清空", lambda: self.dlog.delete("1.0", tk.END), kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        self.dlog = scrolledtext.ScrolledText(
            lc.inner, height=5, wrap=tk.WORD, font=(FONT, 9),
            bg=COLORS["card"], fg=COLORS["text"], insertbackground=COLORS["text"],
            relief="flat", borderwidth=0, highlightthickness=1,
            highlightbackground=COLORS["border"], highlightcolor=COLORS["primary"])
        self.dlog.pack(fill=tk.BOTH, expand=True, padx=SP["l"], pady=(0, SP["m"] + 4))
        self.dlog.tag_config("err", foreground=COLORS["err"])
        self.dlog.tag_config("ok", foreground=COLORS["ok"])
        self.dlog.tag_config("info", foreground=COLORS["primary"])
        self.dlog.tag_config("warn", foreground=COLORS["warn"])

        self._dlog("用法：填 测站 / 年 / 年积日 → 点『① 检索』看 BKG 上有哪些文件 → "
                   "确认后点『② 下载并整理』。", "info")
        self._dlog("程序会自动下载 观测 + 混合导航 + IGS 最终产品(SP3/CLK)，做 Hatanaka 解压，", "info")
        self._dlog("整理成 sample_data/<STATION>_<YYYY><DDD>/{obs,gnss,model,result}，并生成可直接 -x 的 xml。", "info")
        self._dlog("注意：BKG 只提供 IGS 最终产品（纯 GPS），生成的配置是 GPS-only 浮点解。\n")
        if fetcher is None:
            self._dlog("⚠ 数据获取助手模块未加载（缺「数据获取助手.py」），下载功能不可用。", "err")
        elif self.all_stations:
            self._dlog(f"站名框已载入 {len(self.all_stations)} 个 BKG 活跃站（输入即自动补全），"
                       f"其中 {len(self.archived)} 个已建停机档案、会给出橙色 ⚠ 提示。\n", "info")
        self._on_station_change()
        self.root.after(1500, self._run_warm)   # 开页面先把当前日期的目录热一下

    # ---- 使用帮助页 ----
    def _build_help_tab(self):
        h = tk.Frame(self.nb, bg=COLORS["bg"])
        self.nb.add(h, text="  使用帮助  ")
        h.columnconfigure(0, weight=1)
        h.rowconfigure(0, weight=1)

        card = Card(h, "怎么用（三步走）+ 常见问题")
        card.grid(row=0, column=0, sticky="nsew", padx=SP["l"], pady=(SP["m"], SP["m"]))
        txt = scrolledtext.ScrolledText(
            card.inner, wrap=tk.WORD, font=(FONT, 9), bg=COLORS["card"],
            fg=COLORS["text"], relief="flat", borderwidth=0, highlightthickness=1,
            highlightbackground=COLORS["border"], highlightcolor=COLORS["primary"])
        txt.pack(fill=tk.BOTH, expand=True, padx=SP["l"], pady=(0, SP["m"]))
        txt.tag_config("h", foreground=COLORS["primary"], font=(FONT, 10, "bold"))
        txt.tag_config("b", foreground=COLORS["text"], font=(FONT, 9, "bold"))

        def put(t, tag=None):
            txt.insert(tk.END, t + "\n", tag)

        put("一、三步跑通一次 PPP 解算", "h")
        put("  ① 『数据下载』页：填 测站 / 年 / 年积日 → ① 检索 → ② 下载并整理。")
        put("     程序会自动：下载观测+导航+IGS精密产品 → Hatanaka 解压 → 按 GREAT 命名 →")
        put(f"     整理到 sample_data/<站名>_<年><日>/{{obs,gnss,model,result}} → 生成 xml。")
        put("  ② 回到『PPP 解算』页：确认主程序 / 数据目录 / 配置方案 → 开始解算。")
        put("  ③ 解算完点『Python 出图』或『批量出图』，图、CSV、精度报告都在")
        put(f"     {OUT_DIR}")
        put("")
        put("二、几个省事的小功能", "h")
        put("  · 设置记忆：路径、站名、窗口大小关窗口时自动存，下次打开原样恢复")
        put("  · 自动出图：勾上后解算成功自动接着出图，不用再点一次")
        put("  · 编辑配置：直接打开选中的 xml，手改完保存即可生效")
        put("  · 导出日志：Ctrl+S，把运行日志存成 txt，写论文贴报错很方便")
        put("  · 日期换算：填年积日自动显示是几月几号星期几")
        put("  · 连续下载多天：勾选后填结束 DOY，一次性把几天数据都拉下来（可中断）")
        put("  · 快捷键：F5 开始解算 / Esc 停止 / Ctrl+L 清空日志 / Ctrl+S 导出日志")
        put("")
        put("三、常见问题", "h")
        put("  Q1 点了开始解算，程序没任何输出就退出？", "b")
        put("      缺 Visual C++ 2015-2022 运行库（x64），装 vc_redist.x64.exe；")
        put("      同时确认 LibGREATrd.dll、LibGnutrd.dll 和 exe 在同一目录。")
        put("  Q2 解算能跑，但 flt 只有两行表头？", "b")
        put("      轨道没读到。IGS 产品必须保持官方文件名")
        put("      （IGS0OPSFIN_<YYYY><DDD>0000_01D_*.SP3 / *.CLK），改名会让程序找不到。")
        put("  Q3 为什么解出来是浮点解、没有模糊度固定？", "b")
        put("      BKG 镜像只提供 IGS 最终产品（纯 GPS），所以自动下载的数据只能做")
        put("      GPS-only 浮点解。要固定解得自己准备多系统（含 GAL）产品 + SEARCH 模式。")
        put("  Q4 检索到某站某天没数据？", "b")
        put("      多半是该站真的停机了。站名后面会显示建档状态：")
        put("      ✓ 已有停机档案（会给出橙色 ⚠ 提示）/ ○ 未建档 / ? 清单里没有这个站。")
        put("  Q5 想换台电脑用？", "b")
        put("      把整个 GUI启动器 目录（含 stations_list.json、station_outages.json）")
        put("      拷过去，装好 Python 3.13 + pip install hatanaka，再装 GREAT-PVT 即可。")
        put("  Q6 检索有时十几秒、有时一秒就出来？", "b")
        put("      BKG 某一天的目录页有 200 多 KB，第一次查这天只能整页拉下来（慢）；")
        put("      拉到之后程序会记住文件名格式，之后同站换天只发一次 HEAD 确认（快），")
        put("      同一天查别的站则直接命中本地缓存。改完日期右下角还会后台预读，")
        put("      日志里出现『后台已预读…』就说明已经热好了，点检索基本秒回。")
        put("  Q7 出完图在哪看？除了『分析结果』文件夹，程序里也有『结果预览』页", "b")
        put("      出图时图会一边生成一边显示在『结果预览』标签页（缩略图），")
        put("      双击缩略图用系统看图器打开大图；想看全部就点该页『刷新预览』。")
        put("  Q8 怎么用 RTKLIB（rnx2rtkp/convbin/实时流）？", "b")
        put("      新增了『RTKLIB 工具』页：先设好 RTKLIB 的 bin 目录（点『探测』确认），")
        put("      再进对应子页填文件跑。没装 RTKLIB 也能勾『演示模式』看完整流程；")
        put("      rnx2rtkp 跑完的 .pos 会自动出 ENU 图并跳到『结果预览』，和 GREAT-PVT 一样。")
        put("  Q9 『后处理定位』页那几个文件还要手动填吗？", "b")
        put("      不用。数据下载完（或点了『用这份数据解算』）程序会自动把")
        put("      观测 / 星历 / 输出 .pos 按 <站>_<年><日>/{obs,gnss,result} 的约定填好；")
        put("      换了数据想重填，点该页『从数据目录回填』即可。")
        txt.config(state=tk.DISABLED)

    # ---- RTKLIB 工具页（把高须知宏的 RTKLIB 纯 C 程序也接进 GUI）----
    def _build_rtklib_tab(self):
        if rtk is None:
            f = tk.Frame(self.nb, bg=COLORS["bg"])
            self.nb.add(f, text="  RTKLIB 工具  ")
            tk.Label(f, text="⚠ rtklib_tools.py 未加载（纯 Python 单点定位不受影响，仍可用）。",
                     bg=COLORS["bg"], fg=COLORS["muted"]).pack(padx=SP["l"], pady=SP["m"])
            nb2 = ttk.Notebook(f)
            nb2.pack(fill=tk.BOTH, expand=True, padx=SP["l"], pady=SP["m"])
            self._build_rtk_py_spp(nb2)
            self._build_rtk_azel(nb2)
            self._build_rtk_anubis(nb2)
            return

        f = tk.Frame(self.nb, bg=COLORS["bg"])
        self.nb.add(f, text="  RTKLIB 工具  ")
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)

        # ---- 顶部：RTKLIB 目录 + 探测状态 ----
        top = Card(f, "RTKLIB 目录（含 rnx2rtkp.exe / convbin.exe / str2str.exe / rtkrcv.exe）")
        top.grid(row=0, column=0, sticky="ew", padx=SP["l"], pady=(SP["m"], 0))

        row = tk.Frame(top.inner, bg=COLORS["card"]); row.pack(fill=tk.X, pady=(0, SP["s"]))
        tk.Label(row, text="bin 目录", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(row, textvariable=self.rtk_var, font=(FONT, 9),
                 relief="flat", highlightthickness=1,
                 highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, fill=tk.X,
                                                       expand=True, padx=SP["s"])
        RButton(row, "浏览…", lambda: self._rtk_browse_dir(), kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        RButton(row, "探测", self._rtk_detect, kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        RButton(row, "去下载", self._rtk_download, kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))

        row2 = tk.Frame(top.inner, bg=COLORS["card"]); row2.pack(fill=tk.X, pady=(0, SP["s"]))
        tk.Label(row2, textvariable=self.rtk_status, bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Checkbutton(row2, text="演示模式（没装 RTKLIB 也能跑通全流程看效果）",
                      variable=self.rtk_demo, bg=COLORS["card"], fg=COLORS["text"],
                      font=(FONT, 9), borderwidth=0,
                      command=self._rtk_detect).pack(side=tk.LEFT, padx=SP["l"])

        # ---- 子标签页：后处理定位 / 格式转换 / 实时流 ----
        nb2 = ttk.Notebook(f)
        nb2.grid(row=1, column=0, sticky="nsew", padx=SP["l"], pady=SP["m"])

        self._build_rtk_solve(nb2)
        self._build_rtk_conv(nb2)
        self._build_rtk_stream(nb2)
        self._build_rtk_py_spp(nb2)
        self._build_rtk_azel(nb2)
        self._build_rtk_anubis(nb2)

        self._rtk_detect()

    def _rtk_browse_dir(self):
        d = filedialog.askdirectory(title="选择 RTKLIB 的 bin 目录（含 rnx2rtkp.exe 等）")
        if d:
            self.rtk_var.set(d)
            self._rtk_detect()

    def _rtk_download(self):
        try:
            webbrowser.open(rtk.DOWNLOAD_URL)
            self._say(f"已打开下载页：{rtk.DOWNLOAD_URL}", "info")
            self._say("下载 RTKLIB_2.4.3_b34.zip → 解压 → 把『bin 目录』指向解压出的 bin/。", "info")
        except Exception as e:
            self._say(f"打开下载页失败：{e}", "err")

    def _rtk_detect(self):
        # 目录框为空时，自动把探测到的第一个可用 bin 目录填进去（省得手动找）
        if not self.rtk_var.get().strip():
            for d in rtk.candidate_bin_dirs():
                if any(os.path.isfile(os.path.join(d, e)) for e in rtk.TOOLS.values()):
                    self.rtk_var.set(d)
                    break
        d = self.rtk_var.get().strip() or None
        found = rtk.find_all(d)
        ok = [t for t, p in found.items() if p]
        miss = [t for t, p in found.items() if not p]
        if not ok:
            if self.rtk_demo.get():
                self.rtk_status.set("演示模式：未检测到 RTKLIB，将用内置示例数据演示")
            else:
                self.rtk_status.set("未检测到 RTKLIB（设置 bin 目录，或勾选演示模式 / 点『去下载』）")
        else:
            msg = "已检测到：" + ", ".join(ok)
            if miss:
                msg += f" ｜ 缺失：{', '.join(miss)}"
            self.rtk_status.set(msg)

    def _rtk_pick(self, var, title, filetypes, multi=False, save=False):
        if save:
            p = filedialog.asksaveasfilename(title=title, filetypes=filetypes)
        elif multi:
            p = filedialog.askopenfilenames(title=title, filetypes=filetypes)
            p = ";".join(p) if p else ""
        else:
            p = filedialog.askopenfilename(title=title, filetypes=filetypes)
        if p:
            var.set(p)

    def _rtk_row(self, parent, label, var, browse, width=46):
        r = tk.Frame(parent, bg=COLORS["card"]); r.pack(fill=tk.X, pady=2)
        tk.Label(r, text=label, width=12, anchor="w", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(r, textvariable=var, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, fill=tk.X,
                                                        expand=True, padx=SP["s"])
        RButton(r, "浏览…", browse, kind="ghost").pack(side=tk.LEFT, padx=(SP["s"], 0))
        return r

    # ---- 子页 1：后处理定位 rnx2rtkp ----
    def _build_rtk_solve(self, nb2):
        p = tk.Frame(nb2, bg=COLORS["bg"]); nb2.add(p, text="  后处理定位  ")
        p.columnconfigure(0, weight=1); p.rowconfigure(0, weight=1)

        card = Card(p, "rnx2rtkp —— RINEX 观测 → 坐标解（单点 / PPP / 相对定位）")
        card.grid(row=0, column=0, sticky="nsew", padx=SP["l"], pady=SP["m"])
        body = tk.Frame(card.inner, bg=COLORS["card"]); body.pack(fill=tk.BOTH, expand=True,
                                                                 pady=(0, SP["m"]), padx=SP["l"])

        self.rtk_rover = tk.StringVar()
        self.rtk_base = tk.StringVar()
        self.rtk_nav = tk.StringVar()
        self.rtk_conf = tk.StringVar()
        self.rtk_out = tk.StringVar()

        ft_obs = [("RINEX OBS", "*.obs *.rnx *.crx *.??o"), ("All", "*.*")]
        ft_nav = [("NAV/SP3/CLK", "*.nav *.rnx *.sp3 *.clk *.eph"), ("All", "*.*")]
        ft_conf = [("RTKLIB conf", "*.conf"), ("All", "*.*")]
        ft_pos = [("POS", "*.pos"), ("All", "*.*")]

        self._rtk_row(body, "流动站观测", self.rtk_rover,
                      lambda: self._rtk_pick(self.rtk_rover, "选流动站观测文件", ft_obs))
        self._rtk_row(body, "基准站观测", self.rtk_base,
                      lambda: self._rtk_pick(self.rtk_base, "选基准站观测（相对定位才需要，可空）", ft_obs))
        self._rtk_row(body, "星历/钟差", self.rtk_nav,
                      lambda: self._rtk_pick(self.rtk_nav, "选星历/钟差（可多选，分号分隔）", ft_nav, multi=True))
        self._rtk_row(body, "配置文件", self.rtk_conf,
                      lambda: self._rtk_pick(self.rtk_conf, "选 rnx2rtkp 配置（可选）", ft_conf))
        self._rtk_row(body, "输出 .pos", self.rtk_out,
                      lambda: self._rtk_pick(self.rtk_out, "选 .pos 输出位置", ft_pos, save=True))

        # 定位模式：没选配置文件时必须显式传给 rnx2rtkp（它的内置默认会按相对定位处理而失败）
        mr = tk.Frame(body, bg=COLORS["card"]); mr.pack(fill=tk.X, pady=(SP["s"], 0))
        tk.Label(mr, text="定位模式", bg=COLORS["card"], fg=COLORS["text"],
                 font=(FONT, 9), width=10, anchor="w").pack(side=tk.LEFT)
        # 注意：变量名不能用 self.rtk_mode —— 那是实时流页的 str2str/rtkrcv 单选，会冲突
        self.rtk_posmode = tk.StringVar(value=RTK_MODES[0])
        tk.OptionMenu(mr, self.rtk_posmode, *RTK_MODES).pack(side=tk.LEFT, padx=(0, SP["m"]))
        tk.Label(mr, text="（选了配置文件时，以配置文件里的 pos1-posmode 为准）",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).pack(side=tk.LEFT)

        r = tk.Frame(body, bg=COLORS["card"]); r.pack(fill=tk.X, pady=(SP["s"], 0))
        RButton(r, "从数据目录回填", self._rtk_autofill, kind="ghost"
                ).pack(side=tk.LEFT, padx=(0, SP["s"]))
        RButton(r, "生成默认配置", self._rtk_gen_conf, kind="ghost"
                ).pack(side=tk.LEFT, padx=(0, SP["s"]))
        self.rtk_run_btn = RButton(r, "开始解算", self.run_rtk_rnx2rtkp, kind="primary")
        self.rtk_run_btn.pack(side=tk.LEFT)
        tk.Label(r, text="提示：下载完数据后本页会自动回填；单点/PPP 只填流动站+星历，相对定位再填基准站。",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).pack(side=tk.LEFT, padx=SP["l"])

        # 从别的子页切回本页时，如果流动站还空着就悄悄按数据目录回填一次
        def _on_sub_tab(_e=None):
            try:
                if nb2.index(nb2.select()) == 0 and not self.rtk_rover.get().strip():
                    self._rtk_fill_from_day(None, quiet=True)
            except Exception:
                pass
        nb2.bind("<<NotebookTabChanged>>", _on_sub_tab)

    # ---- 从已下载的数据目录自动回填（省得一个个点『浏览…』）----
    # 数据下载页整理出来的目录结构固定是 <站>_<年><日>/{obs,gnss,model,result}，
    # 按这个约定就能把文件认全。观测有 RINEX3 长名（.rnx/.crx）和 RINEX2
    # 短名（.25o，未解压是 .25d）两种，都要认。
    _RTK_OBS_PATS = ("*.rnx", "*.crx", "*.[0-9][0-9][oO]", "*.[0-9][0-9][dD]")
    _RTK_NAV_PATS = ("*.nav", "*.[0-9][0-9][nN]", "*.[0-9][0-9][pP]",
                     "*.[0-9][0-9][gG]", "BRDC*.rnx")

    def _rtk_guess_day_dir(self, allow_fallback=True):
        """猜一份"刚下好、能直接解算"的数据目录，返回 (目录, 是否兜底猜的)。

        顺序：下载页最后一天 → 解算页当前数据目录 → sample_data 里最近改动的
        <站>_<年><日>。最后这档是"兜底"，quiet 模式下不启用——免得用户没选目录时
        被悄悄填成另一份数据。
        """
        if self.last_fetched and os.path.isdir(self.last_fetched):
            return self.last_fetched, False
        d = self.data_var.get().strip()
        if d and os.path.isdir(d):
            return d, False
        if not allow_fallback:
            return None, False
        root = os.path.join(BASE, "sample_data")
        days = []
        if os.path.isdir(root):
            for n in os.listdir(root):
                if re.fullmatch(r"[A-Za-z0-9]{4}_\d{7}", n):
                    p = os.path.join(root, n)
                    if os.path.isdir(os.path.join(p, "obs")):
                        days.append(p)
        if not days:
            return None, False
        days.sort(key=lambda p: os.path.getmtime(p), reverse=True)
        return days[0], True

    @staticmethod
    def _rtk_pick_file(dirs, pats, skip=None):
        """在若干目录里按通配符顺序找第一个命中的文件。"""
        for d in dirs:
            if not os.path.isdir(d):
                continue
            for pat in pats:
                for p in sorted(glob.glob(os.path.join(d, pat))):
                    if skip and skip(p):
                        continue
                    return p
        return None

    @staticmethod
    def _day_tag(path):
        """从文件名里抠出 YYYYDDD（如 COD0OPSFIN_20250800000_... → 2025080）。"""
        m = re.search(r"(20\d{2})(\d{3})", os.path.basename(path))
        return (m.group(1) + m.group(2)) if m else None

    @classmethod
    def _rtk_pick_precise(cls, day_dir, day_tag):
        """在 gnss\\ 里挑一份 SP3 + 一份 CLK。

        只在**能成对**时才返回（只给轨道不给钟差，RTKLIB 会拿广播钟去配精密轨道，
        反而更容易解歪）。文件名里带日期的（COD0OPSFIN_2025080…）会和数据目录的
        日期对一下，对不上就不用——防止拿错天的产品去解。
        """
        gdir = os.path.join(day_dir, "gnss")
        if not os.path.isdir(gdir):
            return []

        def pick(patterns):
            for pat in patterns:
                hits = []
                for p in sorted(glob.glob(os.path.join(gdir, pat))):
                    t = cls._day_tag(p)
                    if day_tag and t and t != day_tag:
                        continue          # 日期对不上，跳过
                    hits.append(p)
                if hits:
                    return hits[0]
            return None

        sp3 = pick(("*.SP3", "*.sp3"))
        clk = pick(("*.CLK", "*.clk"))
        return [sp3, clk] if (sp3 and clk) else []

    def _rtk_autofill(self):
        """按钮用：按数据目录回填，成功/失败都会给用户回话。"""
        self._rtk_fill_from_day(None, quiet=False)

    def _rtk_fill_from_day(self, day_dir=None, quiet=False):
        """把数据目录里的 观测 / 星历 / 输出位置 填进『后处理定位』页。

        quiet=True 时不弹窗不刷日志，只用于"切页/下载完"的顺手回填。
        """
        if day_dir:
            day, guessed = day_dir, False
        else:
            # quiet（下载完/切页的顺手回填）不允许兜底乱猜；手动点按钮才允许
            day, guessed = self._rtk_guess_day_dir(allow_fallback=not quiet)
        if not day or not os.path.isdir(day):
            if not quiet:
                messagebox.showinfo(
                    "没找到数据目录",
                    "还没有可用的数据目录。\n\n"
                    "先到『数据下载』页检索并下载；\n"
                    "已经下过的话，在『PPP 解算』页选好数据目录，再回来点回填。")
            return False

        search_dirs = [os.path.join(day, "obs"), day, os.path.join(day, "gnss")]
        # BRDC 广播星历也是 .rnx，别把它当观测文件挑走了
        skip_brdc = lambda p: os.path.basename(p).upper().startswith("BRDC")
        obs = self._rtk_pick_file(search_dirs, self._RTK_OBS_PATS, skip=skip_brdc)
        if not obs:
            if not quiet:
                messagebox.showwarning(
                    "没找到观测文件",
                    "在下面这些位置都没找到 RINEX 观测文件：\n"
                    + "\n".join("  " + d for d in search_dirs[:2]))
            return False
        nav = self._rtk_pick_file(search_dirs, self._RTK_NAV_PATS)

        # 目录名 <站>_<YYYYDDD> 里的日期，用来给精密产品"对表"
        dm = re.search(r"_(\d{7})$", os.path.basename(os.path.normpath(day)))
        navs = ([nav] if nav else []) + self._rtk_pick_precise(day, dm.group(1) if dm else None)

        self.rtk_rover.set(obs)
        if navs:
            self.rtk_nav.set(";".join(navs))
        # 输出 .pos 放数据目录的 result\ 下，和 GREAT-PVT 的结果摆一起
        sta = os.path.basename(os.path.normpath(day)).split("_")[0] or "rover"
        out_dir = os.path.join(day, "result")
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError:
            out_dir = day
        self.rtk_out.set(os.path.join(out_dir, f"{sta}_rtklab.pos"))

        if not quiet:
            lines = [f"已按数据目录回填（{day}）",
                     f"  流动站观测  {os.path.basename(obs)}"]
            if navs:
                lines.append("  星历/钟差   " + " ; ".join(os.path.basename(x) for x in navs))
            else:
                lines.append("  星历/钟差   没找到（单点定位必须要有，请手动选）")
            lines.append(f"  输出 .pos   {sta}_rtklab.pos")
            tail = os.path.basename(obs).lower()
            if tail.endswith((".crx", ".25d")) or re.search(r"\.[0-9]{2}d$", tail):
                lines.append("  ⚠ 观测还是压缩态（.crx/.??d），先到『格式转换』页解压再解算。")
            if guessed:
                lines.append("  （这是 sample_data 里最近改动的数据目录；不对的话，"
                             "先在『PPP 解算』页选好数据目录，再回来点回填）")
            self._say("\n".join(lines), "ok" if navs else "warn")
        return True

    def _rtk_gen_conf(self):
        p = filedialog.asksaveasfilename(title="保存默认 rnx2rtkp 配置",
                                         defaultextension=".conf",
                                         filetypes=[("conf", "*.conf")])
        if not p:
            return
        if rtk.write_default_conf(p):
            self.rtk_conf.set(p)
            self._say(f"已生成默认配置：{p}", "ok")
        else:
            self.rtk_conf.set(p)
            self._say(f"配置已存在，直接引用：{p}", "info")

    def _rtk_tool_ok(self, tool, mock):
        """工具缺失时询问是否改用演示模式。返回 (是否继续执行, 是否用演示模式)。

        背景：RTKLIB 官方 Windows 包只附带 rnx2rtkp / convbin 等少数几个 exe，
        str2str、rtkrcv 只给了源码（依赖 POSIX 的 unistd.h/termios.h，官方不提供
        Windows 版）。所以缺工具时不能干瞪眼报错，给个降级到演示模式的出口。
        """
        if mock:
            return True, True
        bin_dir = self.rtk_var.get().strip() or None
        if rtk.find_tool(tool, bin_dir):
            return True, False
        have = [t for t, p in rtk.find_all(bin_dir).items() if p]
        tip = f"\n\n当前 RTKLIB 目录下已装：{'、'.join(have)}" if have else \
              "\n\n当前 RTKLIB 目录下一个工具都没找到（目录可能没设对）。"
        self._say(f"没找到 {rtk.TOOLS[tool]}，询问是否改用演示模式…", "info")
        ok = messagebox.askyesno(
            f"没找到 {rtk.TOOLS[tool]}",
            f"在当前 RTKLIB 目录下没找到 {rtk.TOOLS[tool]}。{tip}\n\n"
            "说明：RTKLIB 官方 Windows 包没有附带这个 exe（str2str / rtkrcv 只提供源码，"
            "且依赖 POSIX 接口，官方不发行 Windows 版）。\n\n"
            "是否改用【演示模式】继续？（只演示日志流程，不产生真实结果）")
        if ok:
            self.rtk_demo.set(True)
            self._say(f"已切换为演示模式运行 {tool}（不会产生真实结果）。", "info")
        return ok, ok

    def run_rtk_rnx2rtkp(self):
        rover = self.rtk_rover.get().strip()
        if not rover or not os.path.isfile(rover):
            messagebox.showerror("缺流动站观测", "请先选择流动站观测文件。")
            return
        base = self.rtk_base.get().strip()
        navs = [x for x in self.rtk_nav.get().strip().split(";") if x]
        out = self.rtk_out.get().strip()
        if not out:
            out = os.path.join(os.path.dirname(rover),
                               os.path.splitext(os.path.basename(rover))[0] + ".pos")
        out = os.path.abspath(out)
        self.rtk_out.set(out)
        conf = self.rtk_conf.get().strip() or None
        mock = self.rtk_demo.get()
        go, mock = self._rtk_tool_ok("rnx2rtkp", mock)
        if not go:
            return
        # 没选配置文件时怎么给 rnx2rtkp 传模式，分两种情况：
        #   1) single/dgps/static/kinematic 这些模式会自己从观测里把坐标解出来，
        #      用 `-p <序号>` 就够了。
        #   2) ppp-kine / ppp-static / ppp-fixed 必须有**先验坐标**才动得起来。
        #      只给 `-p` 的话 rnx2rtkp 拿 (0,0,0) 当初值，卫星全在地平线下，
        #      最后得到一个**空的 .pos（0 历元）**而不是报错——很容易被当成数据坏了。
        #      所以 PPP 模式自动落一份配置（ant1-postype=rinexhead 读 RINEX 头
        #      的 APPROX POSITION XYZ），顺手把能找着的天线表也带上。
        options = None
        if not conf and not mock:
            label = self.rtk_posmode.get()
            mode_idx = RTK_MODES.index(label) if label in RTK_MODES else 0
            if mode_idx in rtk.PPP_MODE_INDEXES:
                conf = self._rtk_auto_conf(mode_idx, rover, out)
            if not conf:
                options = ["-p", RTK_MODE_CODE.get(label, "0")]
        try:
            obs = [rover] + ([base] if base else [])
            cmd = rtk.build_rnx2rtkp_cmd(obs, navs, out, conf, options,
                                         bin_dir=self.rtk_var.get().strip() or None, mock=mock)
        except Exception as e:
            messagebox.showerror("命令构造失败", str(e))
            return
        self._rtk_plot_target = out           # 跑完拿这个 .pos 去出图（预览清空/跳页在 _finish 里做）
        cwd = os.path.dirname(out)
        self._start(cmd, cwd, "RTKLIB 后处理定位 (rnx2rtkp)")

    def _rtk_auto_conf(self, mode_idx, rover, out):
        """PPP 模式没给配置文件时，自动落一份能跑的配置。失败返回 None（退回 -p）。"""
        try:
            d = os.path.dirname(out) or os.path.dirname(rover)
            name = rtk.MODE_NAMES_CONF[int(mode_idx)]
            p = os.path.join(d, f"rnx2rtkp_{name}.conf")
            # 天线表：优先 RTKLIB 自带的完整 igs14（<RTKLIB根>/data/ant），
            # 那份既带卫星也带接收机天线；只有卫星天线的千万别用（详见 find_antenna_atx）
            near = [os.path.join(os.path.dirname(os.path.abspath(rover)), "model"),
                    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(rover))),
                                 "model")]
            atx = rtk.find_antenna_atx(near)
            # 天线型号 + 对中差直接从 RINEX 头读，这样结果是标石中心而不是相位中心
            rtk.write_conf_for_mode(p, mode_idx, atx=atx, rover=rover)
            self.rtk_conf.set(p)
            self._say(f"「{name}」需要先验坐标，已自动生成配置：{os.path.basename(p)}"
                      f"（ant1-postype=rinexhead，从 RINEX 头读近似坐标）", "info")
            if atx:
                rx = rtk._has_receiver_antennas(atx)
                self._say(f"  已锁定天线改正表：{atx}"
                          + ("（含接收机天线）" if rx else
                             " —— 这份只有卫星天线，接收机 PCV/PCO 没改正，高程可能差十几厘米！"),
                          "warn" if not rx else "info")
            else:
                self._say("  没找到 ANTEX 天线表：不做接收机 PCV，高程可能差十几厘米。"
                          "建议把 igs14.atx 放到 RTKLIB 的 data/ant/ 或本软件 model/ 下。",
                          "warn")
            ant = rtk.read_rinex_antenna(rover)
            if ant and ant.get("anttype"):
                e, n, u = ant.get("antdel") or (0.0, 0.0, 0.0)
                self._say(f"  天线型号 {ant['anttype'].strip()}，对中差 "
                          f"E={e:.4f} N={n:.4f} U={u:.4f} m（读自 RINEX 头）", "info")
            else:
                self._say("  RINEX 头里没读到天线型号/对中差：高程可能差几厘米。", "info")
            return p
        except Exception as e:
            self._say(f"自动生成配置失败（退回 -p 模式）：{e}", "err")
            return None

    # ---- 子页 4：纯 Python 单点定位（免下载 RTKLIB）----
    def _build_rtk_py_spp(self, nb2):
        p = tk.Frame(nb2, bg=COLORS["bg"]); nb2.add(p, text="  Python 单点定位（免下载）  ")
        p.columnconfigure(0, weight=1); p.rowconfigure(0, weight=1)

        card = Card(p, "Python 单点定位（SPP）—— 纯 Python 实现，无需下载 / 编译 RTKLIB")
        card.grid(row=0, column=0, sticky="nsew", padx=SP["l"], pady=SP["m"])
        body = tk.Frame(card.inner, bg=COLORS["card"]); body.pack(fill=tk.BOTH, expand=True,
                                                                 pady=(0, SP["m"]), padx=SP["l"])

        self.py_obs = tk.StringVar()
        self.py_nav = tk.StringVar()
        self.py_sp3 = tk.StringVar()
        self.py_use_sp3 = tk.BooleanVar(value=False)
        self.py_out = tk.StringVar()
        self.py_el = tk.StringVar(value="15")
        self.py_iono = tk.BooleanVar(value=True)   # True=Klobuchar, False=关闭
        self.py_trop = tk.BooleanVar(value=True)

        ft_obs = [("RINEX OBS", "*.obs *.rnx *.crx *.??o"), ("All", "*.*")]
        ft_nav = [("NAV/SP3", "*.nav *.n *.sp3 *.rnx"), ("All", "*.*")]
        ft_pos = [("POS", "*.pos"), ("All", "*.*")]

        self._rtk_row(body, "观测文件", self.py_obs,
                      lambda: self._rtk_pick(self.py_obs, "选观测文件", ft_obs))
        self._rtk_row(body, "广播星历", self.py_nav,
                      lambda: self._rtk_pick(self.py_nav, "选广播星历", ft_nav))
        # SP3 精密星历（可选）
        rsp3 = tk.Frame(body, bg=COLORS["card"]); rsp3.pack(fill=tk.X, pady=2)
        tk.Checkbutton(rsp3, text="用 SP3 精密星历", variable=self.py_use_sp3,
                       bg=COLORS["card"], fg=COLORS["text"], font=(FONT, 9), borderwidth=0,
                       command=self._set_py_sp3_enabled
                       ).pack(side=tk.LEFT)
        self.py_sp3_entry = tk.Entry(rsp3, textvariable=self.py_sp3, font=(FONT, 9),
                                     relief="flat", highlightthickness=1,
                                     highlightbackground=COLORS["border"],
                                     highlightcolor=COLORS["primary"])
        self.py_sp3_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=SP["s"])
        self.py_sp3_btn = RButton(rsp3, "浏览…",
                                  lambda: self._rtk_pick(self.py_sp3, "选 SP3 精密星历（可选）", ft_nav),
                                  kind="ghost")
        self.py_sp3_btn.pack(side=tk.LEFT, padx=(SP["s"], 0))
        self._set_py_sp3_enabled()   # 按勾选态初始化可用/灰显
        self._rtk_row(body, "输出 .pos", self.py_out,
                      lambda: self._rtk_pick(self.py_out, "选 .pos 输出位置", ft_pos, save=True))

        # 选项行：截止高度角 / 电离层 / 对流层
        ropt = tk.Frame(body, bg=COLORS["card"]); ropt.pack(fill=tk.X, pady=(SP["s"], 0))
        tk.Label(ropt, text="截止高度角", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(ropt, textvariable=self.py_el, width=6, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        tk.Checkbutton(ropt, text="电离层 Klobuchar", variable=self.py_iono,
                       bg=COLORS["card"], fg=COLORS["text"], font=(FONT, 9), borderwidth=0
                       ).pack(side=tk.LEFT, padx=SP["l"])
        tk.Checkbutton(ropt, text="对流层 Saastamoinen", variable=self.py_trop,
                       bg=COLORS["card"], fg=COLORS["text"], font=(FONT, 9), borderwidth=0
                       ).pack(side=tk.LEFT, padx=SP["l"])

        rrun = tk.Frame(body, bg=COLORS["card"]); rrun.pack(fill=tk.X, pady=(SP["s"], 0))
        RButton(rrun, "开始解算", self.run_rtk_py_spp, kind="primary"
                ).pack(side=tk.LEFT)
        tk.Label(rrun, text="纯 Python 算，结果同样画成 ENU 图（与 RTKLIB 页一致）。",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).pack(side=tk.LEFT, padx=SP["l"])

    def run_rtk_py_spp(self):
        obs = self.py_obs.get().strip()
        if not obs or not os.path.isfile(obs):
            messagebox.showerror("缺观测文件", "请先选择观测文件（RINEX OBS）。")
            return
        nav = self.py_nav.get().strip()
        if not nav or not os.path.isfile(nav):
            messagebox.showerror("缺广播星历", "请先选择广播星历（NAV）。")
            return
        # 截止高度角必须是合法数字
        try:
            elv = float(self.py_el.get().strip() or "15")
            if not (0.0 <= elv < 90.0):
                raise ValueError
        except ValueError:
            messagebox.showerror("截止高度角无效",
                                 "截止高度角需填 0~90 之间的数字（例如 15）。")
            return
        out = self.py_out.get().strip()
        if not out:
            out = os.path.join(os.path.dirname(obs),
                               os.path.splitext(os.path.basename(obs))[0] + "_pyrtk.pos")
        out = os.path.abspath(out)
        self.py_out.set(out)

        py = next((p for p in PY_CANDIDATES
                   if os.path.isfile(p) or p == "python"), None)
        if not py:
            messagebox.showerror("缺 Python", "没找到可用的 Python 解释器（用于跑纯 Python 定位）。")
            return
        if not os.path.isfile(PYRTK_SPP_RUN):
            messagebox.showerror("缺脚本", f"没找到运行器：\n{PYRTK_SPP_RUN}")
            return

        cmd = [py, PYRTK_SPP_RUN, "--obs", obs, "--nav", nav,
               "--out", out, "--el", self.py_el.get().strip() or "15"]
        use_sp3 = False
        if self.py_use_sp3.get():
            sp3 = self.py_sp3.get().strip()
            if sp3 and os.path.isfile(sp3):
                use_sp3 = True
            elif sp3:
                self._say(f"注意：勾选了 SP3 但找不到文件：{sp3}，将仅用广播星历。", "info")
                messagebox.showwarning("SP3 未找到",
                                       f"勾选了 SP3 但找不到文件：\n{sp3}\n\n将仅使用广播星历解算。")
            else:
                self._say("注意：勾选了 SP3 但未指定文件，将仅用广播星历。", "info")
        if use_sp3:
            cmd += ["--sp3", sp3]
        cmd += ["--iono", "klob" if self.py_iono.get() else "off"]
        if self.py_trop.get():
            cmd += ["--trop"]

        self._rtk_plot_target = out
        cwd = os.path.dirname(PYRTK_SPP_RUN)
        self._say("说明：纯 Python 单频 SPP 是近似解，精度约 20-60 m（系统性偏差），"
                  "用于演示 RTKLIB 风格定位流程，非 PPP 固定解。", "info")
        self._start(cmd, cwd, "Python 单点定位 (pyrtk_gnss)")

    def load_py_spp_sample(self):
        """一键填入示例数据（BJFS 2025/Day080），教学演示可直接跑。"""
        d = os.path.join(BASE, "sample_data", "BJFS_2025080")
        obs = os.path.join(d, "obs", "bjfs0800.25o")
        nav = os.path.join(d, "gnss", "brdc0800.25n")
        sp3 = os.path.join(d, "gnss", "IGS_orb.sp3")
        if not (os.path.isfile(obs) and os.path.isfile(nav)):
            messagebox.showerror(
                "示例数据缺失",
                f"没找到示例数据，期望在：\n{d}\n\n"
                f"请确认 sample_data/BJFS_2025080 目录存在。")
            return
        self.py_obs.set(obs)
        self.py_nav.set(nav)
        if os.path.isfile(sp3):
            self.py_sp3.set(sp3)
            self.py_use_sp3.set(True)
        self.py_el.set("15")
        self.py_iono.set(True)
        self.py_trop.set(True)
        if not self.py_out.get().strip():
            self.py_out.set(os.path.join(os.path.dirname(obs), "bjfs0800_pyrtk.pos"))
        self._set_py_sp3_enabled()
        self._say("已载入示例数据 BJFS 2025/Day080（观测 + 广播星历 + SP3），"
                  "直接点『开始解算』即可。", "ok")

    def _set_py_sp3_enabled(self):
        """SP3 勾选框联动：勾上才让路径框 / 浏览按钮可用。"""
        st = tk.NORMAL if self.py_use_sp3.get() else tk.DISABLED
        if getattr(self, "py_sp3_entry", None):
            self.py_sp3_entry.config(state=st)
        if getattr(self, "py_sp3_btn", None):
            self.py_sp3_btn.config(state=st)

    # ---- 子页：卫星高度角 / 方位角（纯 Python，星历 + 测站 → CSV + 天空图）----
    def _build_rtk_azel(self, nb2):
        p = tk.Frame(nb2, bg=COLORS["bg"]); nb2.add(p, text="  高度角/方位角  ")
        p.columnconfigure(0, weight=1); p.rowconfigure(0, weight=1)

        card = Card(p, "卫星高度角 / 方位角 —— 选一份星历（广播 NAV 或精密 SP3 都行），"
                       "填测站坐标，算出每颗卫星的方位角/高度角，出 CSV 和天空图")
        card.grid(row=0, column=0, sticky="nsew", padx=SP["l"], pady=SP["m"])
        body = tk.Frame(card.inner, bg=COLORS["card"]); body.pack(fill=tk.BOTH, expand=True,
                                                                 pady=(0, SP["m"]), padx=SP["l"])

        self.az_eph = tk.StringVar()
        self.az_lat = tk.StringVar()
        self.az_lon = tk.StringVar()
        self.az_hgt = tk.StringVar()
        self.az_t0 = tk.StringVar()
        self.az_t1 = tk.StringVar()
        self.az_step = tk.StringVar(value="900")
        self.az_cutoff = tk.StringVar(value="5")
        self.az_img_fmt = tk.StringVar(value="JPG")   # 出图格式：PNG / JPG / SVG / PDF
        self.az_sys = {"G": tk.BooleanVar(value=True), "C": tk.BooleanVar(value=True),
                       "E": tk.BooleanVar(value=True), "R": tk.BooleanVar(value=True)}

        # 打开就预填示例星历（BJFS 2025-03-21 + IGS 精密星历）。
        # 示例数据跟着程序包一起走，所以打开即可直接点『计算并出图』，不用先找文件。
        _s = self._azel_sample_eph()
        if _s:
            self.az_eph.set(_s)
            self.az_lat.set("39.6086")
            self.az_lon.set("115.8885")
            self.az_hgt.set("87")
            self.az_t0.set("2025-03-21 00:00:00")
            self.az_t1.set("2025-03-21 23:59:00")

        ft_eph = [("星历", "*.sp3 *.eph *.nav *.rnx *.??n *.??g *.??l *.??c *.??p"),
                  ("All", "*.*")]
        self._rtk_row(body, "星历文件", self.az_eph,
                      lambda: self._rtk_pick(self.az_eph, "选星历（广播 NAV 或精密 SP3）", ft_eph))

        # 测站坐标一行三格：纬度 / 经度 / 高程
        rsite = tk.Frame(body, bg=COLORS["card"]); rsite.pack(fill=tk.X, pady=2)
        tk.Label(rsite, text="测站坐标", width=12, anchor="w", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT)
        for lbl, var, w in (("纬度°", self.az_lat, 10), ("经度°", self.az_lon, 10),
                            ("高程m", self.az_hgt, 9)):
            tk.Label(rsite, text=lbl, bg=COLORS["card"], fg=COLORS["muted"],
                     font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["s"], 2))
            tk.Entry(rsite, textvariable=var, width=w, font=(FONT, 9), relief="flat",
                     highlightthickness=1, highlightbackground=COLORS["border"],
                     highlightcolor=COLORS["primary"]).pack(side=tk.LEFT)

        # 时间范围（留空 = 自动用星历覆盖时段）
        rtime = tk.Frame(body, bg=COLORS["card"]); rtime.pack(fill=tk.X, pady=2)
        tk.Label(rtime, text="时间范围", width=12, anchor="w", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Label(rtime, text="起", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["s"], 2))
        tk.Entry(rtime, textvariable=self.az_t0, width=19, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT)
        tk.Label(rtime, text="止（可留空=星历全程）", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["s"], 2))
        tk.Entry(rtime, textvariable=self.az_t1, width=19, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT)
        tk.Label(rtime, text="格式 2025-03-21 00:00:00", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 8)).pack(side=tk.LEFT, padx=SP["s"])

        # 选项行：采样间隔 / 截止高度角 / 系统勾选
        ropt = tk.Frame(body, bg=COLORS["card"]); ropt.pack(fill=tk.X, pady=(SP["s"], 0))
        tk.Label(ropt, text="采样间隔(s)", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(ropt, textvariable=self.az_step, width=6, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(ropt, text="截止高度角°", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 2))
        tk.Entry(ropt, textvariable=self.az_cutoff, width=5, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(ropt, text="图片格式", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 2))
        ttk.Combobox(ropt, textvariable=self.az_img_fmt, width=5, state="readonly",
                     values=("PNG", "JPG", "SVG", "PDF"), font=(FONT, 9)
                     ).pack(side=tk.LEFT, padx=SP["s"])
        for k, name in (("G", "GPS"), ("C", "北斗"), ("E", "Galileo"), ("R", "GLONASS")):
            tk.Checkbutton(ropt, text=name, variable=self.az_sys[k],
                           bg=COLORS["card"], fg=COLORS["text"], font=(FONT, 9),
                           borderwidth=0).pack(side=tk.LEFT, padx=(SP["l"], 0))

        rrun = tk.Frame(body, bg=COLORS["card"]); rrun.pack(fill=tk.X, pady=(SP["s"], 0))
        RButton(rrun, "计算并出图", self.run_rtk_azel, kind="primary"
                ).pack(side=tk.LEFT)
        RButton(rrun, "填入示例数据(BJFS)", self._azel_fill_sample, kind="ghost"
                ).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(rrun, text="结果存到 分析结果\\azel_时间戳\\（CSV + 天空图），完成后自动进『结果预览』。",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).pack(side=tk.LEFT, padx=SP["l"])

    def _azel_sample_eph(self):
        """示例星历的绝对路径（优先 SP3 精密星历，没有就退回广播星历）；找不到返回 None。"""
        d = os.path.join(BASE, "sample_data", "BJFS_2025080")
        for p in (os.path.join(d, "gnss", "IGS_orb.sp3"),
                  os.path.join(d, "gnss", "brdc0800.25n")):
            if os.path.isfile(p):
                return p
        return None

    def _azel_fill_sample(self):
        """一键填入示例：BJFS（北京房山）2025-03-21 全天 + IGS 精密星历。"""
        eph = self._azel_sample_eph()
        if not eph:
            messagebox.showerror("示例数据缺失",
                                 f"没找到示例星历，期望在：\n"
                                 f"{os.path.join(BASE, 'sample_data', 'BJFS_2025080')}\n\n"
                                 f"请确认 sample_data/BJFS_2025080 目录存在。")
            return
        self.az_eph.set(eph)
        self.az_lat.set("39.6086")
        self.az_lon.set("115.8885")
        self.az_hgt.set("87")
        self.az_t0.set("2025-03-21 00:00:00")
        self.az_t1.set("2025-03-21 23:59:00")
        self.az_step.set("900")
        self.az_cutoff.set("5")
        self._say("已填入示例：BJFS（北京房山）2025-03-21 全天，直接点『计算并出图』即可。", "ok")

    def run_rtk_azel(self):
        eph = self.az_eph.get().strip()
        if not eph or not os.path.isfile(eph):
            messagebox.showerror("缺星历文件", "请先选择星历文件（广播 .nav/.??n 或精密 .sp3）。")
            return
        try:
            lat = float(self.az_lat.get().strip())
            lon = float(self.az_lon.get().strip())
            hgt = float(self.az_hgt.get().strip() or "0")
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                raise ValueError
        except ValueError:
            messagebox.showerror("测站坐标无效",
                                 "纬度填 -90~90、经度填 -180~180（十进制度），"
                                 "高程可留空按 0 算（对角度影响极小）。")
            return
        t0 = self.az_t0.get().strip()
        t1 = self.az_t1.get().strip()
        for t in (t0, t1):
            if t:
                try:
                    dt.datetime.strptime(t, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    messagebox.showerror("时间格式不对",
                                         f"时间要写成 2025-03-21 00:00:00 这种格式：\n{t}")
                    return
        try:
            step = float(self.az_step.get().strip() or "900")
            cutoff = float(self.az_cutoff.get().strip() or "0")
            if step <= 0 or not (-90.0 <= cutoff <= 90.0):
                raise ValueError
        except ValueError:
            messagebox.showerror("参数无效", "采样间隔要为正数（秒）；截止高度角填 0~90。")
            return
        syss = "".join(k for k in ("G", "C", "E", "R") if self.az_sys[k].get())
        if not syss:
            messagebox.showerror("没选系统",
                                 "至少勾选一个卫星系统（GPS / 北斗 / Galileo / GLONASS）。")
            return
        if not os.path.isfile(SAT_AZEL):
            messagebox.showerror("缺脚本", f"没找到计算程序：\n{SAT_AZEL}")
            return

        is_sp3 = eph.lower().endswith((".sp3", ".eph"))
        out = self._out_dir(None, tag="azel")
        stem = os.path.splitext(os.path.basename(eph))[0]
        csv_out = os.path.join(out, stem + "_azel.csv")
        fmt = (self.az_img_fmt.get() or "JPG").strip().lower()
        if fmt not in ("png", "jpg", "jpeg", "svg", "pdf"):
            fmt = "png"
        png_out = os.path.join(out, stem + "_skyplot." + fmt)

        argv = ["--sp3" if is_sp3 else "--nav", eph,
                "--site", f"{lat},{lon},{hgt}",
                "--step", str(step), "--cutoff", str(cutoff), "--sys", syss,
                "--out", csv_out, "--plot", png_out]
        if t0:
            argv += ["--start", t0]
        if t1:
            argv += ["--end", t1]

        self._say(f"星历：{os.path.basename(eph)}（{'SP3 精密星历' if is_sp3 else '广播星历'}）", "info")
        self._say(f"测站：纬度 {lat}° 经度 {lon}° 高程 {hgt} m ｜ "
                  f"采样 {step}s ｜ 截止高度角 {cutoff}° ｜ 系统 {syss}", "info")
        self._say(f"输出目录：{out}", "info")
        self._preview_pending = True
        self._preview_baseline = self._list_out_pngs()
        self._preview_clear()
        self._in_plot_task = True   # 出图任务：完成后别连锁"自动出图"

        # 优先同进程调用：把 sat_azel.py 当模块 import 进来直接跑。
        # 打包成 exe 后机器上未必有 Python，这条路径是唯一能算的；
        # 有 Python 时也走这条，省掉一次解释器启动，日志回显更快。
        mod = self._load_sat_azel()
        if mod is not None:
            self._start_inline(lambda q: self._azel_inline(mod, argv, q),
                               os.path.dirname(SAT_AZEL),
                               "卫星高度角/方位角计算 (sat_azel)", " ".join(argv))
            return

        py = next((p for p in PY_CANDIDATES
                   if os.path.isfile(p) or p == "python"), None)
        if not py:
            messagebox.showerror("缺 Python", "没找到可用的 Python 解释器（用于跑 az/el 计算）。")
            return
        self._start([py, SAT_AZEL] + argv, os.path.dirname(SAT_AZEL),
                    "卫星高度角/方位角计算 (sat_azel)")

    def _load_sat_azel(self):
        """把 sat_azel.py 当模块加载进来（供同进程调用）；失败返回 None。"""
        try:
            if not os.path.isfile(SAT_AZEL):
                return None
            import importlib.util
            spec = importlib.util.spec_from_file_location("sat_azel", SAT_AZEL)
            if spec is None or spec.loader is None:
                return None
            mod = importlib.util.module_from_spec(spec)
            sys.modules["sat_azel"] = mod
            spec.loader.exec_module(mod)
            return mod
        except Exception:
            return None

    def _azel_inline(self, mod, argv, q):
        """同进程跑 sat_azel.main()，把它的 print 一行行喂进日志队列。"""

        class _QueueWriter:
            def write(self, s):
                for line in str(s).splitlines():
                    if line.strip():
                        q.put(line.rstrip())
                return len(s)

            def flush(self):
                pass

            def reconfigure(self, *a, **k):
                pass

            encoding = "utf-8"
            errors = "replace"

        old = sys.stdout
        sys.stdout = _QueueWriter()
        try:
            return mod.main(argv)
        finally:
            sys.stdout = old

    # ---- 子页 2b：数据质量检测 Anubis ----
    def _build_rtk_anubis(self, nb2):
        p = tk.Frame(nb2, bg=COLORS["bg"]); nb2.add(p, text="  数据质量检测(Anubis)  ")
        p.columnconfigure(0, weight=1); p.rowconfigure(0, weight=1)

        # 拆成两个子页：单文件检测 / 批量处理（避免一页塞太满）
        nb3 = ttk.Notebook(p)
        nb3.grid(row=0, column=0, sticky="nsew", padx=SP["l"], pady=SP["m"])
        sub1 = tk.Frame(nb3, bg=COLORS["bg"]); nb3.add(sub1, text="  单文件检测  ")
        sub1.columnconfigure(0, weight=1); sub1.rowconfigure(0, weight=1)
        sub2 = tk.Frame(nb3, bg=COLORS["bg"]); nb3.add(sub2, text="  批量处理  ")
        sub2.columnconfigure(0, weight=1); sub2.rowconfigure(0, weight=1)

        card = Card(sub1, "数据质量检测（Anubis）—— 选观测文件（建议配上广播星历），"
                        "自动改正时间/测站跑 G-Nut/Anubis，出完整率、多路径、天空图等质量图")
        card.grid(row=0, column=0, sticky="nsew", padx=SP["l"], pady=SP["m"])
        body = tk.Frame(card.inner, bg=COLORS["card"]); body.pack(fill=tk.BOTH, expand=True,
                                                                 pady=(0, SP["m"]), padx=SP["l"])

        self.an_obs = tk.StringVar()
        self.an_nav = tk.StringVar()
        self.an_exe = tk.StringVar()
        self.an_site = tk.StringVar()      # 留空 = 自动从 RINEX 头 MARKER NAME 读
        self.an_t0 = tk.StringVar()        # 留空 = 自动读 TIME OF FIRST OBS
        self.an_t1 = tk.StringVar()        # 留空 = 自动读 TIME OF LAST OBS
        self.an_int = tk.StringVar(value="30")
        self.an_cut = tk.StringVar(value="10")
        self.an_img_fmt = tk.StringVar(value="JPG")   # 出图格式：PNG / JPG / SVG / PDF
        self.an_plots = {"summary": tk.BooleanVar(value=True),
                         "ratio": tk.BooleanVar(value=True),
                         "multipath": tk.BooleanVar(value=True),
                         "elevation": tk.BooleanVar(value=True),
                         "skyplot": tk.BooleanVar(value=True),
                         "visibility": tk.BooleanVar(value=True),
                         "snr": tk.BooleanVar(value=False)}

        # 自动探测 Anubis.exe（bin\Anubis\ → 包根 → 手选）
        exe0 = find_anubis_exe_local(ANUBIS_EXE_CANDIDATES)
        if exe0:
            self.an_exe.set(exe0)

        ft_obs = [("观测文件", "*.25o *.??o *.rnx *.obs"), ("All", "*.*")]
        self._rtk_row(body, "观测文件", self.an_obs,
                      lambda: self._rtk_pick(self.an_obs, "选观测文件（RINEX o / rnx）", ft_obs))
        ft_nav = [("广播星历", "*.??n *.rnx *.*nav"), ("All", "*.*")]
        self._rtk_row(body, "广播星历", self.an_nav,
                      lambda: self._rtk_pick(self.an_nav, "选广播星历（高度角/天空图需要）", ft_nav))
        ft_exe = [("Anubis 程序", "Anubis.exe"), ("All", "*.*")]
        self._rtk_row(body, "Anubis.exe", self.an_exe,
                      lambda: self._rtk_pick(self.an_exe, "选 Anubis.exe（G-Nut/Anubis 2.x）", ft_exe))

        # 测站 + 时间范围（都可留空 = 自动从观测文件头读）
        rauto = tk.Frame(body, bg=COLORS["card"]); rauto.pack(fill=tk.X, pady=2)
        tk.Label(rauto, text="测站 4 字码", width=12, anchor="w", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(rauto, textvariable=self.an_site, width=8, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(rauto, text="（留空=自动读头）", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 8)).pack(side=tk.LEFT)
        tk.Label(rauto, text="时间 起", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 2))
        tk.Entry(rauto, textvariable=self.an_t0, width=19, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT)
        tk.Label(rauto, text="止", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["s"], 2))
        tk.Entry(rauto, textvariable=self.an_t1, width=19, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT)
        tk.Label(rauto, text="（留空=自动读头）", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 8)).pack(side=tk.LEFT)

        # 选项行：采样间隔 / 截止高度角 / 图片格式
        ropt = tk.Frame(body, bg=COLORS["card"]); ropt.pack(fill=tk.X, pady=(SP["s"], 0))
        tk.Label(ropt, text="采样间隔(s)", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(ropt, textvariable=self.an_int, width=6, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(ropt, text="截止高度角°", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 2))
        tk.Entry(ropt, textvariable=self.an_cut, width=5, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(ropt, text="图片格式", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 2))
        ttk.Combobox(ropt, textvariable=self.an_img_fmt, width=5, state="readonly",
                     values=("PNG", "JPG", "SVG", "PDF"), font=(FONT, 9)
                     ).pack(side=tk.LEFT, padx=SP["s"])

        # 出图内容勾选行
        rpl = tk.Frame(body, bg=COLORS["card"]); rpl.pack(fill=tk.X, pady=(SP["s"], 0))
        tk.Label(rpl, text="出图内容", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        PLT_NAMES = [("summary", "质量总览"), ("ratio", "完整率"), ("multipath", "多路径"),
                     ("elevation", "高度角分布"), ("skyplot", "天空图"),
                     ("visibility", "起落弧段"), ("snr", "信噪比")]
        for k, name in PLT_NAMES:
            tk.Checkbutton(rpl, text=name, variable=self.an_plots[k],
                           bg=COLORS["card"], fg=COLORS["text"], font=(FONT, 9),
                           borderwidth=0).pack(side=tk.LEFT, padx=(SP["s"], 0))

        rrun = tk.Frame(body, bg=COLORS["card"]); rrun.pack(fill=tk.X, pady=(SP["s"], 0))
        RButton(rrun, "运行质量检测", self.run_rtk_anubis, kind="primary"
                ).pack(side=tk.LEFT)
        RButton(rrun, "生成质量总结", self.gen_anubis_summary, kind="ghost"
                ).pack(side=tk.LEFT, padx=SP["s"])
        RButton(rrun, "填入示例数据(ACRE)", self._anubis_fill_sample, kind="ghost"
                ).pack(side=tk.LEFT, padx=(0, SP["s"]))
        tk.Label(rrun, text="结果存到 分析结果\\anubis_时间戳\\（CSV + 质量图 + 质量总结），完成后自动进『结果预览』。",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).pack(side=tk.LEFT, padx=SP["l"])

        # 批量处理子页（同进程并行跑，冻结 exe 下也无需 Python）
        self._build_rtk_anubis_batch(sub2)

    def _build_rtk_anubis_batch(self, parent):
        card = Card(parent, "批量处理 —— 选一个装有若干观测文件的文件夹，"
                    "一键并行跑完所有站，并出对比分析报告（无需安装 Python）")
        card.grid(row=0, column=0, sticky="nsew", padx=SP["l"], pady=SP["m"])
        body = tk.Frame(card.inner, bg=COLORS["card"]); body.pack(
            fill=tk.BOTH, expand=True, pady=(0, SP["m"]), padx=SP["l"])

        self.b_folder = tk.StringVar()
        self.b_out = tk.StringVar()
        self.b_workers = tk.StringVar(value="8")   # 默认 8 并发（24 路 IO 争抢反而更慢）
        self.b_ele = tk.StringVar(value="10")
        self.b_fmt = tk.StringVar(value="JPG")
        self.b_prune = tk.BooleanVar(value=False)
        self.b_recursive = tk.BooleanVar(value=True)
        self.b_dlnav = tk.BooleanVar(value=False)
        self._batch_stop = threading.Event()
        self._batch_out_root = None
        self.b_btn_run = self.b_btn_stop = self.b_btn_open = None
        self.b_progress = self.b_status = None

        rin = tk.Frame(body, bg=COLORS["card"]); rin.pack(fill=tk.X, pady=2)
        tk.Label(rin, text="数据文件夹", width=12, anchor="w", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(rin, textvariable=self.b_folder, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=SP["s"])
        RButton(rin, "浏览...", lambda: self._pick_dir(self.b_folder,
                 "选装有观测文件的文件夹"), kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))

        rout = tk.Frame(body, bg=COLORS["card"]); rout.pack(fill=tk.X, pady=2)
        tk.Label(rout, text="结果目录", width=12, anchor="w", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(rout, textvariable=self.b_out, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=SP["s"])
        RButton(rout, "浏览...", lambda: self._pick_dir(self.b_out,
                 "选结果输出目录（可留空=自动）"), kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        tk.Label(rout, text="（留空=数据文件夹内 batch_qc_results）",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).pack(side=tk.LEFT)

        ropt = tk.Frame(body, bg=COLORS["card"]); ropt.pack(fill=tk.X, pady=(SP["s"], 0))
        tk.Label(ropt, text="并发数", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(ropt, textvariable=self.b_workers, width=5, font=(FONT, 9),
                 relief="flat", highlightthickness=1,
                 highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(ropt, text="截止高度角°", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 2))
        tk.Entry(ropt, textvariable=self.b_ele, width=5, font=(FONT, 9),
                 relief="flat", highlightthickness=1,
                 highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(ropt, text="图片格式", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 2))
        ttk.Combobox(ropt, textvariable=self.b_fmt, width=5, state="readonly",
                     values=("PNG", "JPG", "SVG", "PDF"), font=(FONT, 9)
                     ).pack(side=tk.LEFT, padx=SP["s"])

        rcfg = tk.Frame(body, bg=COLORS["card"]); rcfg.pack(fill=tk.X, pady=(SP["s"], 0))
        CCheck(rcfg, "修剪独立图片（省磁盘，总结HTML已内嵌）", self.b_prune
               ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        CCheck(rcfg, "递归扫描子目录", self.b_recursive
               ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        CCheck(rcfg, "缺星历时联网补BRDC", self.b_dlnav
               ).pack(side=tk.LEFT, padx=(SP["s"], 0))

        rrun = tk.Frame(body, bg=COLORS["card"]); rrun.pack(fill=tk.X, pady=(SP["s"], 0))
        self.b_btn_run = RButton(rrun, "▶ 开始批量处理", self.run_batch_qc,
                                 kind="primary")
        self.b_btn_run.pack(side=tk.LEFT)
        self.b_btn_stop = RButton(rrun, "中断", self.stop_batch_qc,
                                  kind="danger")
        self.b_btn_stop.pack(side=tk.LEFT, padx=(SP["s"], 0))
        self.b_btn_open = RButton(rrun, "打开结果目录", self._batch_open_out,
                                  kind="ghost")
        self.b_btn_open.pack(side=tk.LEFT, padx=(SP["s"], 0))
        tk.Label(rrun, text="结果大包：每站一个小文件夹（CSV+质量图+该站总结），"
                 "总报告 batch_report.html 放在大包根目录", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 8)).pack(side=tk.LEFT, padx=SP["l"])

        rprog = tk.Frame(body, bg=COLORS["card"]); rprog.pack(fill=tk.X, pady=(SP["s"], 0))
        self.b_progress = ttk.Progressbar(rprog, mode="determinate", length=320)
        self.b_progress.pack(side=tk.LEFT, padx=(0, SP["s"]))
        self.b_status = tk.Label(rprog, text="就绪", bg=COLORS["card"],
                                 fg=COLORS["text"], font=(FONT, 9))
        self.b_status.pack(side=tk.LEFT)

        # 实时运行日志：批量处理时每个站的解压/检测步骤都在这里滚动显示
        rlog = tk.Frame(body, bg=COLORS["card"]); rlog.pack(
            fill=tk.BOTH, expand=True, pady=(SP["s"], 0))
        vsb = ttk.Scrollbar(rlog)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.b_log = tk.Text(rlog, height=10, font=("Consolas", 9),
                             relief="flat", bg="#fbfcfd", fg=COLORS["text"],
                             state=tk.DISABLED, wrap=tk.NONE,
                             yscrollcommand=vsb.set)
        self.b_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.config(command=self.b_log.yview)
        self.b_log_n = 0

        # 批量下载卡片（同一子页下方，下载完自动填到"数据文件夹"）
        self._build_rtk_anubis_bdl(parent)

    def _build_rtk_anubis_bdl(self, parent):
        """批量处理子页下方的批量下载卡片：多测站 × 多天 → BKG 镜像。"""
        parent.rowconfigure(1, weight=0)
        card = Card(parent, "批量下载 —— 填多个测站 + 年 + 年积日范围，"
                            "从 BKG 公共镜像批量抓取观测 + 广播星历（自动 Hatanaka 解压）")
        card.grid(row=1, column=0, sticky="nsew", padx=SP["l"], pady=(0, SP["m"]))
        inner = card.inner

        self.bdl_sites = tk.StringVar(value="BJFS")
        self.bdl_year = tk.StringVar(value=str(dt.date.today().year))
        self.bdl_doy = tk.StringVar()
        self.bdl_out = tk.StringVar()
        self.bdl_workers = tk.StringVar(value="3")
        # 下载镜像：bkg=德国 BKG 官方（对导航电文批量下载限流）
        #          whu=武汉大学 IGS 数据中心国内镜像（不限流）
        self.bdl_mirror = tk.StringVar(value="bkg  BKG 官方（默认，导航有限流）")
        self.bdl_running = False
        self._bdl_stop = threading.Event()
        self._bdl_out_root = None
        self.bdl_tree = None
        self.bdl_status = None
        self.b_btn_dl = self.b_btn_dlstop = self.b_btn_dlopen = None

        r1 = tk.Frame(inner, bg=COLORS["card"]); r1.pack(fill=tk.X, padx=SP["l"],
                                                         pady=(SP["s"], 0))
        tk.Label(r1, text="测站列表", width=10, anchor="w", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(r1, textvariable=self.bdl_sites, width=26, font=(FONT, 9),
                 relief="flat", highlightthickness=1,
                 highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(r1, text="空格/逗号分隔，如 BJFS ACRE AAER", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 8)).pack(side=tk.LEFT,
                                                          padx=(0, SP["m"]))
        tk.Label(r1, text="年", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(r1, textvariable=self.bdl_year, width=5, font=(FONT, 9),
                 relief="flat", highlightthickness=1,
                 highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(r1, text="年积日", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(r1, textvariable=self.bdl_doy, width=14, font=(FONT, 9),
                 relief="flat", highlightthickness=1,
                 highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(r1, text="写法：80 ｜ 80-85 ｜ 80,81,83", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 8)).pack(side=tk.LEFT)

        r2 = tk.Frame(inner, bg=COLORS["card"]); r2.pack(fill=tk.X, padx=SP["l"],
                                                         pady=(SP["xs"], 0))
        tk.Label(r2, text="输出目录", width=10, anchor="w", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(r2, textvariable=self.bdl_out, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=SP["s"])
        RButton(r2, "浏览...", lambda: self._pick_dir(self.bdl_out,
                 "选批量下载的输出目录（可留空=自动）"), kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        tk.Label(r2, text="（留空=数据下载\\batch_时间戳）", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 8)).pack(side=tk.LEFT)

        r3 = tk.Frame(inner, bg=COLORS["card"]); r3.pack(fill=tk.X, padx=SP["l"],
                                                         pady=(SP["s"], 0))
        tk.Label(r3, text="并发数", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(r3, textvariable=self.bdl_workers, width=5, font=(FONT, 9),
                 relief="flat", highlightthickness=1,
                 highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=SP["s"])
        # 下载镜像：BKG 官方 vs 武大国内镜像。BKG 对导航电文批量下载限流，
        # 多站多天批量抓取时切武大镜像最稳。
        tk.Label(r3, text="下载镜像", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["m"], 0))
        ttk.Combobox(r3, textvariable=self.bdl_mirror, width=30,
                     state="readonly",
                     values=["bkg  BKG 官方（默认，导航有限流）",
                             "whu  武大国内镜像（不限流）"]
                     ).pack(side=tk.LEFT, padx=SP["s"])
        self.b_btn_dl = RButton(r3, "⬇ 开始批量下载", self.run_batch_download,
                                kind="primary")
        self.b_btn_dl.pack(side=tk.LEFT, padx=SP["m"])
        self.b_btn_dlstop = RButton(r3, "中断", self.stop_batch_download,
                                    kind="danger")
        self.b_btn_dlstop.pack(side=tk.LEFT, padx=(0, SP["s"]))
        self.b_btn_dlopen = RButton(r3, "打开目录", self._bdl_open_out,
                                    kind="ghost")
        self.b_btn_dlopen.pack(side=tk.LEFT, padx=(0, SP["s"]))
        self.bdl_status = tk.Label(r3, text="就绪", bg=COLORS["card"],
                                   fg=COLORS["text"], font=(FONT, 9))
        self.bdl_status.pack(side=tk.LEFT, padx=SP["m"])

        r4 = tk.Frame(inner, bg=COLORS["card"]); r4.pack(fill=tk.X, padx=SP["l"],
                                                         pady=(SP["s"], SP["m"]))
        self.bdl_tree = ttk.Treeview(
            r4, columns=("sd", "st", "note"), displaycolumns=("sd", "st", "note"),
            show="headings", height=6, selectmode="browse")
        self.bdl_tree.heading("sd", text="测站_日期")
        self.bdl_tree.column("sd", width=150, anchor="w")
        self.bdl_tree.heading("st", text="结果")
        self.bdl_tree.column("st", width=110, anchor="w")
        self.bdl_tree.heading("note", text="说明")
        self.bdl_tree.column("note", width=420, anchor="w")
        vsb = ttk.Scrollbar(r4, orient="vertical", command=self.bdl_tree.yview)
        self.bdl_tree.configure(yscrollcommand=vsb.set)
        self.bdl_tree.pack(side=tk.LEFT, fill=tk.X, expand=True)
        vsb.pack(side=tk.LEFT, fill=tk.Y)
        tk.Label(inner, text="下载结构：每站一个小文件夹（<站>_<年年积日>\\），"
                 "同一天的广播星历共享放在 _nav\\；下载完自动填到上面的『数据文件夹』，"
                 "直接点『开始批量处理』。失败的站会写进 未成功清单.txt。",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).pack(anchor="w", padx=SP["l"], pady=(0, SP["m"]))

    def _load_batch(self):
        """把 batch_qc.py（磁盘文件）当模块加载，供同进程调用；失败返回 None。"""
        try:
            if not os.path.isfile(BATCH_QC):
                return None
            import importlib.util
            spec = importlib.util.spec_from_file_location("batch_qc", BATCH_QC)
            if spec is None or spec.loader is None:
                return None
            mod = importlib.util.module_from_spec(spec)
            sys.modules["batch_qc"] = mod
            spec.loader.exec_module(mod)
            return mod
        except Exception:
            return None

    def _pick_dir(self, var, title):
        cur = var.get().strip()
        d = filedialog.askdirectory(title=title, initialdir=cur or None)
        if d:
            var.set(d)

    def run_batch_qc(self):
        if self.running:
            messagebox.showinfo("忙", "有任务正在运行，请先等它结束。")
            return
        if getattr(self, "bdl_running", False):
            messagebox.showinfo("忙", "批量下载正在进行，请先等它结束。")
            return
        folder = self.b_folder.get().strip()
        if not folder or not os.path.isdir(folder):
            messagebox.showerror("缺数据文件夹", "请先选择装有观测文件的文件夹。")
            return
        out = self.b_out.get().strip() or None
        try:
            workers = max(1, int(self.b_workers.get().strip() or "1"))
            ele = float(self.b_ele.get().strip() or "10")
            if not (0 <= ele <= 90):
                raise ValueError
        except ValueError:
            messagebox.showerror("参数无效", "并发数填正整数；截止高度角填 0~90。")
            return
        fmt = (self.b_fmt.get() or "JPG").strip().lower()
        if fmt not in ("png", "jpg", "jpeg", "svg", "pdf"):
            fmt = "jpg"
        mod = self._load_batch()
        if mod is None:
            messagebox.showerror("缺核心模块", "找不到 batch_qc.py，期望在：\n" + BATCH_QC)
            return
        self._batch_stop.clear()
        self.running = True
        self.btn_run.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.DISABLED)
        self._progress_reset("批量处理中…")
        self.b_status.config(text="扫描中...")
        self.b_progress.config(value=0, maximum=100)
        self._say("开始批量处理：{}".format(folder), "info")
        threading.Thread(
            target=self._batch_run, daemon=True, kwargs=dict(
                mod=mod, folder=folder, out=out, workers=workers, exe=None,
                fmt=fmt, ele=ele, prune=self.b_prune.get(),
                recursive=self.b_recursive.get(), dlnav=self.b_dlnav.get())
        ).start()

    def _batch_run(self, mod, folder, out, workers, exe, fmt, ele, prune,
                   recursive, dlnav):
        try:
            results, out_root = mod.run_batch(
                folder, out=out, workers=workers, exe=exe, fmt=fmt,
                ele_cut=ele, prune=prune, download_nav=dlnav,
                recursive=recursive, resume=True,
                log_cb=lambda s: self.q.put(("__BATCH_LOG__", str(s))),
                progress_cb=lambda d, t, st, stt: self.q.put(
                    ("__BATCH_PROGRESS__", d, t, st, stt)),
                stop_check=lambda: self._batch_stop.is_set())
            self._batch_out_root = out_root
            self.q.put(("__BATCH_DONE__", out_root, bool(results)))
        except Exception:
            import traceback
            for line in traceback.format_exc().splitlines():
                self.q.put(line)
            self.q.put(("__BATCH_DONE__", None, False))

    def stop_batch_qc(self):
        if not self.running:
            return
        self._batch_stop.set()
        self._say("已发送中断信号，正在收尾当前任务…", "warn")

    def _batch_open_out(self):
        d = self._batch_out_root or self.b_out.get().strip() or None
        if d and os.path.isdir(d):
            os.startfile(d)
        else:
            messagebox.showinfo("尚无结果", "还没有生成结果目录。")

    def _batch_progress(self, done, total, station, status):
        if total and total > 0:
            try:
                self.b_progress.config(maximum=total, value=done)
                self._progress(done * 100.0 / total, "批量 {}/{}".format(done, total))
            except Exception:
                pass
        txt = "进度 {}/{}".format(done, total)
        if station:
            txt += " ｜ 最近：{} → {}".format(station, status)
        try:
            self.b_status.config(text=txt)
        except Exception:
            pass
        if status == "start":
            self._say("开始批量处理：共 {} 个任务。".format(total), "info")
            w = getattr(self, "b_log", None)
            if w is not None:
                try:
                    w.config(state=tk.NORMAL)
                    w.delete("1.0", tk.END)
                    w.config(state=tk.DISABLED)
                except Exception:
                    pass
                self.b_log_n = 0

    def _batch_done(self, out_root, ok):
        self.running = False
        self.btn_run.config(state=tk.NORMAL)
        self.btn_stop.config(state=tk.DISABLED)
        self._progress_done("批量完成")
        if out_root and os.path.isdir(out_root):
            self._batch_out_root = out_root
            self.b_status.config(text="完成 → {}".format(os.path.basename(out_root)))
            self._say("✔ 批量处理完成，结果目录：" + out_root, "ok")
            rep = os.path.join(out_root, "batch_report.html")
            csv = os.path.join(out_root, "batch_summary.csv")
            self._say("  报告：{}  总表：{}".format(rep, csv))
            try:
                os.startfile(rep)      # 自动打开对比报告
            except Exception:
                pass
        else:
            self.b_status.config(text="失败 / 中断")

    # ---------- Anubis 批量子页：批量下载 ----------
    def _load_fetch_disk(self):
        """把 data_fetch.py（磁盘文件）当模块加载；失败返回 None。"""
        try:
            if not os.path.isfile(DATA_FETCH):
                return None
            import importlib.util
            spec = importlib.util.spec_from_file_location("data_fetch_disk",
                                                          DATA_FETCH)
            if spec is None or spec.loader is None:
                return None
            mod = importlib.util.module_from_spec(spec)
            sys.modules["data_fetch_disk"] = mod
            spec.loader.exec_module(mod)
            return mod
        except Exception:
            return None

    def run_batch_download(self):
        if self.running or getattr(self, "bdl_running", False):
            messagebox.showinfo("忙", "有任务正在运行，请先等它结束。")
            return
        mod = self._load_fetch_disk()
        if mod is None or not hasattr(mod, "fetch_batch"):
            messagebox.showerror(
                "缺核心模块",
                "找不到 data_fetch.py（或版本太旧、没有 fetch_batch），期望在：\n"
                + DATA_FETCH)
            return
        try:
            sites = mod.parse_sites(self.bdl_sites.get())
            year = int(self.bdl_year.get().strip())
            doys = mod.parse_doy_spec(self.bdl_doy.get(), year=year)
        except ValueError as e:
            messagebox.showerror("输入不对", str(e))
            return
        if not sites:
            messagebox.showerror("缺测站", "请先填测站码（4 位字母/数字）。")
            return
        try:
            workers = max(1, int(self.bdl_workers.get().strip() or "3"))
        except ValueError:
            messagebox.showerror("参数无效", "并发数填正整数。")
            return
        out = self.bdl_out.get().strip() or None
        mirror = (self.bdl_mirror.get().split() or ["bkg"])[0]
        items = [(st, year, d) for st in sites for d in doys]
        self.bdl_running = True
        self._bdl_stop.clear()
        self.btn_run.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.DISABLED)
        self.bdl_tree.delete(*self.bdl_tree.get_children())
        self.bdl_status.config(text="下载中…（{} 个任务）".format(len(items)))
        self._say("=" * 60)
        self._say("开始批量下载：{} 个测站 × {} 天 = {} 个任务".format(
            len(sites), len(doys), len(items)), "info")
        self._say("数据源：{}".format(
            "武大国内镜像（不限流）" if mirror == "whu" else "BKG 官方"), "info")
        threading.Thread(target=self._bdl_run, daemon=True, kwargs=dict(
            mod=mod, items=items, out=out, workers=workers,
            mirror=mirror)).start()

    def _bdl_run(self, mod, items, out, workers, mirror="bkg"):
        try:
            results, out_root = mod.fetch_batch(
                items, out_root=out, workers=workers, mirror=mirror,
                log=lambda s: self.q.put(str(s)),
                progress_cb=lambda d, t, st, y, dd, status, note: self.q.put(
                    ("__BDL_PROGRESS__", d, t, st, y, dd, status, note)),
                stop_check=lambda: self._bdl_stop.is_set())
            self._bdl_out_root = out_root
            n_ok = sum(1 for r in results if r["status"].startswith("OK"))
            self.q.put(("__BDL_DONE__", out_root, n_ok, len(results)))
        except Exception:
            import traceback
            for line in traceback.format_exc().splitlines():
                self.q.put(line)
            self.q.put(("__BDL_DONE__", None, 0, 0))

    def stop_batch_download(self):
        if not getattr(self, "bdl_running", False):
            return
        self._bdl_stop.set()
        self._say("已发送中断信号，正在收尾…", "warn")

    def _bdl_open_out(self):
        d = self._bdl_out_root or self.bdl_out.get().strip() or None
        if d and os.path.isdir(d):
            os.startfile(d)
        else:
            messagebox.showinfo("尚无结果", "还没有生成下载目录。")

    def _bdl_progress(self, done, total, st, year, doy, status, note):
        tag = "{}_{}{:03d}".format(st, year, doy)
        label = {"OK": "✔ 成功", "OK_NO_NAV": "⚠ 成功（缺星历）",
                 "FAIL": "✗ 失败"}.get(status, status)
        if self.bdl_tree is not None:
            self.bdl_tree.insert("", tk.END, values=(tag, label, note or ""))
        if self.bdl_status is not None:
            self.bdl_status.config(text="进度 {}/{} ｜ 最近：{} {}".format(
                done, total, tag, status))
        self._say("  {} → {} {}".format(tag, status, note))

    def _bdl_done(self, out_root, n_ok, n_all):
        self.bdl_running = False
        self.btn_run.config(state=tk.NORMAL)
        self.btn_stop.config(state=tk.DISABLED)
        if out_root and os.path.isdir(out_root):
            self._bdl_out_root = out_root
            self.bdl_status.config(text="完成：成功 {}/{}".format(n_ok, n_all))
            self._say("✔ 批量下载完成：成功 {} / {}，目录：{}".format(
                n_ok, n_all, out_root), "ok")
            self._say("失败的站（如有）见目录里的 未成功清单.txt", "info")
            # 自动填到批量处理的数据文件夹，直接开跑
            self.b_folder.set(out_root)
            self._say("已自动填到上方『数据文件夹』，点『▶ 开始批量处理』即可。", "ok")
        else:
            self.bdl_status.config(text="失败 / 中断")
            self._say("✗ 批量下载失败或被中断，请看上方日志。", "err")

    def _anubis_sample_dir(self):
        return os.path.join(BASE, "sample_data", "Anubis_ACRE_2025202")

    def _anubis_fill_sample(self):
        """一键填入示例：ACRE 站 2025-07-20 全天 + 混合广播星历。"""
        d = self._anubis_sample_dir()
        obs = nav = None
        if os.path.isdir(d):
            for f in os.listdir(d):
                low = f.lower()
                if low.endswith((".25o", ".o")) or low.endswith(".rnx") and "brdc" not in low:
                    obs = os.path.join(d, f)
                if "brdc" in low or low.endswith((".n", ".rnx")) and obs:
                    pass
            for f in os.listdir(d):
                low = f.lower()
                if low.startswith("brdc") or low.endswith(".rnx") and f != os.path.basename(obs or ""):
                    nav = os.path.join(d, f)
        if not obs or not os.path.isfile(obs):
            messagebox.showerror("示例数据缺失",
                                 f"没找到示例观测文件，期望在：\n{d}\n\n"
                                 f"请确认 sample_data/Anubis_ACRE_2025202 目录存在。")
            return
        self.an_obs.set(obs)
        if nav and os.path.isfile(nav):
            self.an_nav.set(nav)
        self.an_site.set("")       # 自动读头
        self.an_t0.set("")
        self.an_t1.set("")
        self.an_int.set("30")
        self.an_cut.set("10")
        self._say("已填入示例：ACRE 站 2025-07-20 全天（时间/测站自动从文件头读），"
                  "直接点『运行质量检测』即可。", "ok")

    def run_rtk_anubis(self):
        obs = self.an_obs.get().strip()
        if not obs or not os.path.isfile(obs):
            messagebox.showerror("缺观测文件", "请先选择观测文件（RINEX o / rnx）。")
            return
        nav = self.an_nav.get().strip() or None
        if nav and not os.path.isfile(nav):
            messagebox.showerror("星历不存在", f"广播星历文件不存在：\n{nav}")
            return
        exe = self.an_exe.get().strip() or find_anubis_exe_local(ANUBIS_EXE_CANDIDATES)
        if not exe or not os.path.isfile(exe):
            messagebox.showerror(
                "缺 Anubis.exe",
                "没找到 Anubis.exe（G-Nut/Anubis 数据质量检测程序）。\n\n"
                "期望位置：\n" + "\n".join(ANUBIS_EXE_CANDIDATES) +
                "\n\n也可以在上方手动浏览选择。")
            return
        site = self.an_site.get().strip() or None
        t0 = self.an_t0.get().strip()
        t1 = self.an_t1.get().strip()
        for t in (t0, t1):
            if t:
                try:
                    dt.datetime.strptime(t, "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    messagebox.showerror("时间格式不对",
                                         f"时间要写成 2025-07-20 00:00:00 这种格式：\n{t}")
                    return
        try:
            itv = float(self.an_int.get().strip() or "30")
            cut = float(self.an_cut.get().strip() or "10")
            if itv <= 0 or not (0 <= cut <= 90):
                raise ValueError
        except ValueError:
            messagebox.showerror("参数无效", "采样间隔要为正数（秒）；截止高度角填 0~90。")
            return
        plots = set(k for k, v in self.an_plots.items() if v.get())
        if not plots:
            messagebox.showerror("没选图", "至少勾选一种出图内容。")
            return
        fmt = (self.an_img_fmt.get() or "JPG").strip().lower()
        if fmt not in ("png", "jpg", "jpeg", "svg", "pdf"):
            fmt = "jpg"

        out = self._out_dir(None, tag="anubis")
        self._last_anubis_out = out      # 供『生成质量总结』按钮定位最近的报告
        self._say(f"观测文件：{os.path.basename(obs)}", "info")
        if nav:
            self._say(f"广播星历：{os.path.basename(nav)}", "info")
        self._say(f"Anubis：{exe}", "info")
        self._say(f"输出目录：{out}", "info")
        self._preview_pending = True
        self._preview_baseline = self._list_out_pngs()
        self._preview_clear()
        self._in_plot_task = True   # 出图任务：完成后别连锁"自动出图"

        kw = dict(obs=obs, nav=nav, exe=exe, site=site,
                  beg=t0 or None, end=t1 or None, interval=itv, ele_cut=cut,
                  out=out, fmt=fmt, plots=plots)

        # 优先同进程调用：打包成 exe 后机器上未必有 Python，import 是唯一能跑的路
        mod = self._load_anubis_qc()
        if mod is not None:
            self._start_inline(lambda q: self._anubis_inline(mod, kw, q),
                               os.path.dirname(ANUBIS_QC),
                               "Anubis 数据质量检测", obs)
            return

        py = next((p for p in PY_CANDIDATES
                   if os.path.isfile(p) or p == "python"), None)
        if not py:
            messagebox.showerror("缺 Python", "没找到可用的 Python 解释器（用于解析出图）。")
            return
        argv = [py, ANUBIS_QC, "--obs", obs, "--exe", exe, "--out", out,
                "--fmt", fmt, "--ele-cut", str(cut)]
        if nav:
            argv += ["--nav", nav]
        if site:
            argv += ["--site", site]
        if t0:
            argv += ["--beg", t0]
        if t1:
            argv += ["--end", t1]
        if itv:
            argv += ["--int", str(itv)]
        if plots and len(plots) < 7:
            argv += ["--plots", ",".join(sorted(plots))]
        self._start(argv, os.path.dirname(ANUBIS_QC), "Anubis 数据质量检测")

    def _load_anubis_qc(self):
        """把 anubis_qc.py 当模块加载进来（供同进程调用）；失败返回 None。"""
        try:
            if not os.path.isfile(ANUBIS_QC):
                return None
            import importlib.util
            spec = importlib.util.spec_from_file_location("anubis_qc", ANUBIS_QC)
            if spec is None or spec.loader is None:
                return None
            mod = importlib.util.module_from_spec(spec)
            sys.modules["anubis_qc"] = mod
            spec.loader.exec_module(mod)
            return mod
        except Exception:
            return None

    def _load_qc_summary(self):
        """把 qc_summary.py 当模块加载进来（供同进程调用）；失败返回 None。"""
        try:
            if not os.path.isfile(QC_SUMMARY):
                return None
            import importlib.util
            spec = importlib.util.spec_from_file_location("qc_summary",
                                                          QC_SUMMARY)
            if spec is None or spec.loader is None:
                return None
            mod = importlib.util.module_from_spec(spec)
            sys.modules["qc_summary"] = mod
            spec.loader.exec_module(mod)
            return mod
        except Exception:
            return None

    def gen_anubis_summary(self):
        """对已有 Anubis 结果目录（或手动选的 .xtr）生成质量总结 HTML。"""
        if self.running:
            messagebox.showinfo("忙", "有任务正在运行，请先停止或等它结束。")
            return
        xtr = None
        cand = getattr(self, "_last_anubis_out", None)
        if cand and os.path.isdir(cand):
            xs = [f for f in sorted(os.listdir(cand))
                  if f.lower().endswith(".xtr")]
            if len(xs) == 1:
                xtr = os.path.join(cand, xs[0])
            elif len(xs) > 1:
                xtr = filedialog.askopenfilename(
                    title="该目录有多个报告，选一个", initialdir=cand,
                    filetypes=[("Anubis 报告", "*.xtr")])
        if not xtr:
            xtr = filedialog.askopenfilename(
                title="选 Anubis 质量报告（.xtr）",
                filetypes=[("Anubis 报告", "*.xtr"), ("All", "*.*")])
        if not xtr:
            return
        mod = self._load_qc_summary()
        if mod is None:
            messagebox.showerror("缺模块",
                                 "没找到 qc_summary.py，期望在：\n" + QC_SUMMARY)
            return
        out_dir = os.path.dirname(xtr)

        def fn(q):
            p = mod.generate_summary(
                xtr, img_dir=out_dir, log=lambda s: q.put(str(s)))
            if p:
                q.put("✔ 质量总结：" + p)
                try:
                    os.startfile(p)      # 直接用默认浏览器打开
                except Exception:
                    pass
            return 0 if p else 1

        self._start_inline(fn, os.path.dirname(QC_SUMMARY),
                           "生成质量总结", xtr)

    def _anubis_inline(self, mod, kw, q):
        """同进程跑 anubis_qc.run_all()，日志一行行喂进队列。"""
        return mod.run_all(log=lambda line: q.put(str(line)), **kw)

    # ---- 子页 2：格式转换 convbin ----
    def _build_rtk_conv(self, nb2):
        p = tk.Frame(nb2, bg=COLORS["bg"]); nb2.add(p, text="  格式转换  ")
        p.columnconfigure(0, weight=1); p.rowconfigure(0, weight=1)

        card = Card(p, "convbin —— 原始数据(RTCM/UBX/BIN) → RINEX")
        card.grid(row=0, column=0, sticky="nsew", padx=SP["l"], pady=SP["m"])
        body = tk.Frame(card.inner, bg=COLORS["card"]); body.pack(fill=tk.BOTH, expand=True,
                                                                 pady=(0, SP["m"]), padx=SP["l"])

        self.rtk_in = tk.StringVar()
        self.rtk_outc = tk.StringVar()
        self.rtk_fmt = tk.StringVar(value="o")
        self.rtk_ts = tk.StringVar(); self.rtk_te = tk.StringVar(); self.rtk_tint = tk.StringVar()
        self.rtk_sys = tk.StringVar()

        ft_in = [("RTCM/UBX/BIN/RINEX", "*.*"), ("All", "*.*")]
        ft_out = [("RINEX", "*.obs *.rnx *.nav"), ("All", "*.*")]

        self._rtk_row(body, "输入文件", self.rtk_in,
                      lambda: self._rtk_pick(self.rtk_in, "选输入文件（RTCM/UBX/BIN/RINEX）", ft_in))
        self._rtk_row(body, "输出文件", self.rtk_outc,
                      lambda: self._rtk_pick(self.rtk_outc, "选 RINEX 输出位置", ft_out, save=True))

        r = tk.Frame(body, bg=COLORS["card"]); r.pack(fill=tk.X, pady=2)
        tk.Label(r, text="输入格式", width=12, anchor="w", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT)
        fmtbox = ttk.Combobox(r, textvariable=self.rtk_fmt, width=8, state="readonly",
                              values=[("o", "RINEX OBS"), ("n", "RINEX NAV"), ("r", "RTCM2"),
                                      ("c", "RTCM3"), ("s", "SP3"), ("d", "SBAS"), ("m", "MET"),
                                      ("h", "HERS"), ("j", "JAVAD"), ("l", "LEX"), ("q", "QZSS"),
                                      ("k", "NavSpark")])
        fmtbox.pack(side=tk.LEFT, padx=SP["s"])
        tk.Label(r, text="  起/止/间隔", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["s"], 2))
        for v in (self.rtk_ts, self.rtk_te, self.rtk_tint):
            tk.Entry(r, textvariable=v, width=11, font=(FONT, 9), relief="flat",
                     highlightthickness=1, highlightbackground=COLORS["border"],
                     highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=2)
        tk.Label(r, text="  系统", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["s"], 2))
        tk.Entry(r, textvariable=self.rtk_sys, width=8, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, padx=2)

        r2 = tk.Frame(body, bg=COLORS["card"]); r2.pack(fill=tk.X, pady=(SP["s"], 0))
        self.rtk_conv_btn = RButton(r2, "开始转换", self.run_rtk_convbin, kind="primary")
        self.rtk_conv_btn.pack(side=tk.LEFT)
        tk.Label(r2, text="起止格式 yyyy/mm/dd hh:mm:ss；间隔单位秒；系统如 G,E,C,R,J",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).pack(side=tk.LEFT, padx=SP["l"])

    def run_rtk_convbin(self):
        inp = self.rtk_in.get().strip()
        if not inp or not os.path.isfile(inp):
            messagebox.showerror("缺输入文件", "请先选择输入文件。")
            return
        mock = self.rtk_demo.get()
        go, mock = self._rtk_tool_ok("convbin", mock)
        if not go:
            return
        try:
            cmd = rtk.build_convbin_cmd(
                inp, self.rtk_outc.get().strip() or None, self.rtk_fmt.get(),
                self.rtk_ts.get().strip(), self.rtk_te.get().strip(),
                self.rtk_tint.get().strip(), self.rtk_sys.get().strip(),
                bin_dir=self.rtk_var.get().strip() or None, mock=mock)
        except Exception as e:
            messagebox.showerror("命令构造失败", str(e))
            return
        self._start(cmd, os.path.dirname(os.path.abspath(inp)), "RTKLIB 格式转换 (convbin)")

    # ---- 子页 3：实时流 str2str / rtkrcv ----
    def _build_rtk_stream(self, nb2):
        p = tk.Frame(nb2, bg=COLORS["bg"]); nb2.add(p, text="  实时流  ")
        p.columnconfigure(0, weight=1); p.rowconfigure(0, weight=1)

        card = Card(p, "str2str / rtkrcv —— 实时数据流（勾选「演示模式」也可跑通日志流程）")
        card.grid(row=0, column=0, sticky="nsew", padx=SP["l"], pady=SP["m"])
        body = tk.Frame(card.inner, bg=COLORS["card"]); body.pack(fill=tk.BOTH, expand=True,
                                                                 pady=(0, SP["m"]), padx=SP["l"])

        self.rtk_mode = tk.StringVar(value="str2str")
        self.rtk_instr = tk.StringVar()
        self.rtk_outstr = tk.StringVar()
        self.rtk_opts = tk.StringVar()
        self.rtk_conf2 = tk.StringVar()

        m = tk.Frame(body, bg=COLORS["card"]); m.pack(fill=tk.X, pady=2)
        tk.Radiobutton(m, text="str2str 转发/转换", variable=self.rtk_mode, value="str2str",
                       bg=COLORS["card"], fg=COLORS["text"], font=(FONT, 9)
                       ).pack(side=tk.LEFT, padx=(0, SP["l"]))
        tk.Radiobutton(m, text="rtkrcv 实时定位", variable=self.rtk_mode, value="rtkrcv",
                       bg=COLORS["card"], fg=COLORS["text"], font=(FONT, 9)
                       ).pack(side=tk.LEFT)

        ft_conf = [("RTKLIB conf", "*.conf"), ("All", "*.*")]
        self._rtk_row(body, "输入流", self.rtk_instr, None)
        self._rtk_row(body, "输出流", self.rtk_outstr, None)
        self._rtk_row(body, "配置文件", self.rtk_conf2,
                      lambda: self._rtk_pick(self.rtk_conf2, "选 rtkrcv 配置", ft_conf))

        r = tk.Frame(body, bg=COLORS["card"]); r.pack(fill=tk.X, pady=2)
        tk.Label(r, text="附加参数", width=12, anchor="w", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Entry(r, textvariable=self.rtk_opts, font=(FONT, 9), relief="flat",
                 highlightthickness=1, highlightbackground=COLORS["border"],
                 highlightcolor=COLORS["primary"]).pack(side=tk.LEFT, fill=tk.X,
                                                        expand=True, padx=SP["s"])
        r2 = tk.Frame(body, bg=COLORS["card"]); r2.pack(fill=tk.X, pady=(SP["s"], 0))
        self.rtk_str_btn = RButton(r2, "开始", self.run_rtk_stream, kind="primary")
        self.rtk_str_btn.pack(side=tk.LEFT)
        tk.Label(r2, text="示例：ntrip://user:pass@host:2101/MOUNT ｜ serial://COM3:115200:8:n:1:off",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).pack(side=tk.LEFT, padx=SP["l"])

    def run_rtk_stream(self):
        mode = self.rtk_mode.get()
        mock = self.rtk_demo.get()
        go, mock = self._rtk_tool_ok(mode, mock)   # str2str / rtkrcv 官方没给 Windows 版
        if not go:
            return
        try:
            if mode == "str2str":
                ins = self.rtk_instr.get().strip()
                outs = self.rtk_outstr.get().strip()
                if not ins or not outs:
                    messagebox.showerror("缺流地址", "请输入输入流和输出流。")
                    return
                opts = self.rtk_opts.get().strip().split() if self.rtk_opts.get().strip() else []
                cmd = rtk.build_str2str_cmd(ins, outs, opts,
                                            bin_dir=self.rtk_var.get().strip() or None,
                                            mock=mock)
                title = "RTKLIB 实时流 (str2str)"
                cwd = "."
            else:
                conf = self.rtk_conf2.get().strip()
                if not conf or not os.path.isfile(conf):
                    messagebox.showerror("缺配置", "rtkrcv 需要配置文件(.conf)。")
                    return
                cmd = rtk.build_rtkrcv_cmd(conf,
                                           bin_dir=self.rtk_var.get().strip() or None,
                                           mock=mock)
                title = "RTKLIB 实时定位 (rtkrcv)"
                cwd = os.path.dirname(os.path.abspath(conf))
        except Exception as e:
            messagebox.showerror("命令构造失败", str(e))
            return
        # 实时任务：用全局 停止 按钮即可中断
        self._start(cmd, cwd, title)

    # ---- 结果预览页（出图时除了存到文件夹，也把图直接显示在程序里）----
    def _build_preview_tab(self):
        f = tk.Frame(self.nb, bg=COLORS["bg"])
        self.nb.add(f, text="  结果预览  ")
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)

        # 工具条
        bar = tk.Frame(f, bg=COLORS["card"])
        bar.grid(row=0, column=0, sticky="ew", padx=SP["l"], pady=(SP["m"], 0))
        RButton(bar, "刷新预览", self._preview_refresh, kind="ghost"
                ).pack(side=tk.LEFT, padx=(0, SP["s"]))
        RButton(bar, "打开输出目录", self.open_analysis, kind="ghost"
                ).pack(side=tk.LEFT, padx=(0, SP["s"]))
        RButton(bar, "清空预览", self._preview_clear, kind="ghost"
                ).pack(side=tk.LEFT)
        self.preview_hint = tk.Label(bar, text="还没有图", bg=COLORS["card"],
                                     fg=COLORS["muted"], font=(FONT, 9))
        self.preview_hint.pack(side=tk.RIGHT)

        # 滚动容器 + 自适应列数网格（窄窗口 2 列，宽窗口最多 4 列）
        cv = tk.Canvas(f, bg=COLORS["bg"], highlightthickness=0)
        cv.grid(row=1, column=0, sticky="nsew",
                padx=SP["l"], pady=(SP["s"], SP["m"]))
        sb = ttk.Scrollbar(f, orient=tk.VERTICAL, command=cv.yview)
        sb.grid(row=1, column=1, sticky="ns", pady=(SP["s"], SP["m"]))
        cv.configure(yscrollcommand=sb.set)
        grid = tk.Frame(cv, bg=COLORS["bg"])

        # 网格保持自然宽度（卡片紧凑），在画布里水平居中；画布宽度变了重排列数
        self._grid_win = cv.create_window((0, 0), window=grid, anchor="nw")
        cv.bind("<Configure>", lambda e: self._preview_relayout())
        grid.bind("<Configure>",
                  lambda e: cv.configure(scrollregion=cv.bbox("all")))

        # 滚轮：绑在整个预览页上（指针在缩略图上也能滚），离开页面就解绑
        def _wheel(e):
            cv.yview_scroll(int(-1 * (e.delta / 120)), "units")
        f.bind("<Enter>", lambda e: cv.bind_all("<MouseWheel>", _wheel))
        f.bind("<Leave>", lambda e: cv.unbind_all("<MouseWheel>"))

        # 空状态提示（没图时摆在网格正中）
        self.preview_empty = tk.Label(
            grid, text="还没有图\n\n点『Python 出图』或『刷新预览』后，\n"
                       "输出目录里的所有结果图会显示在这里\n（单击缩略图用系统看图器打开）",
            bg=COLORS["bg"], fg=COLORS["muted"], font=(FONT, 10), justify="center")
        self.preview_empty.grid(row=0, column=0, columnspan=4, pady=60)

        self.preview_canvas = cv
        self.preview_grid = grid
        self.preview_cells = []          # 预览卡片，按加入顺序重排
        self._preview_ncols = 0
        self.preview_tab = f
        self._preview_update_hint()

    def _preview_load_img(self, path):
        """读 PNG/JPG 成可在 Label 显示的 PhotoImage（等比缩到统一盒子内）。"""
        if _HAVE_PIL:
            try:
                im = Image.open(path)
                im.thumbnail((PREVIEW_TW, PREVIEW_TH), Image.LANCZOS)
                return ImageTk.PhotoImage(im)
            except Exception:
                pass
        # 回退：Tk 原生（Tk 8.6 支持 PNG，但不缩放）
        try:
            return tk.PhotoImage(file=path)
        except Exception:
            return None

    def _preview_add(self, path):
        """往预览网格追加一张图（去重）。必须在主线程调用。"""
        if path in self._preview_paths or not os.path.isfile(path):
            return
        img = self._preview_load_img(path)
        if img is None:
            # 非位图（PDF/SVG 等）无法直接内嵌预览，显示占位卡，单击用系统程序打开
            if os.path.splitext(path)[1].lower() in (".pdf", ".svg", ".eps", ".ps"):
                self._preview_add_placeholder(path)
            return
        self._preview_paths.append(path)
        self._preview_imgs.append(img)   # 保活，避免被 GC 后图变空白

        # 首张图出现时撤掉空状态提示
        if getattr(self, "preview_empty", None) is not None:
            try:
                self.preview_empty.grid_forget()
            except Exception:
                pass
            self.preview_empty = None

        # 统一卡片：固定大小的图片盒（图等比缩放居中）+ 文件名行，高矮一致不出参差
        cell = tk.Frame(self.preview_grid, bg=COLORS["card"],
                        highlightthickness=1, highlightbackground=COLORS["border"])
        box = tk.Frame(cell, bg=COLORS["card"])
        box.pack(padx=6, pady=(6, 0))
        box.pack_propagate(False)
        box.configure(width=PREVIEW_TW + 12, height=PREVIEW_TH + 8)
        lbl = tk.Label(box, image=img, bg=COLORS["card"], cursor="hand2")
        lbl.place(relx=0.5, rely=0.5, anchor="center")

        # 文件名带子目录（相对输出目录），一眼看出是哪次/哪个站的图
        try:
            rel = os.path.relpath(path, OUT_DIR)
        except Exception:
            rel = os.path.basename(path)
        if len(rel) > 46:
            rel = rel[:22] + "…" + rel[-22:]
        fn = tk.Label(cell, text=rel, bg=COLORS["card"],
                      fg=COLORS["muted"], font=(FONT, 8), cursor="hand2")
        fn.pack(padx=6, pady=(4, 6))

        def _open(e=None, p=path):
            try:
                os.startfile(p)
            except Exception:
                pass

        def _enter(e, w=cell):
            w.configure(highlightbackground=COLORS["primary"])
        def _leave(e, w=cell):
            w.configure(highlightbackground=COLORS["border"])
        for w in (cell, box, lbl, fn):
            w.bind("<Enter>", _enter)
            w.bind("<Leave>", _leave)
        lbl.bind("<Button-1>", _open)
        fn.bind("<Button-1>", _open)
        n = len(self._preview_paths)
        self.preview_cells.append(cell)
        self._preview_relayout()
        self._preview_update_hint()

    def _preview_add_placeholder(self, path):
        """非位图（PDF/SVG 等）无法内嵌缩略图，显示占位卡，单击用系统程序打开。"""
        if path in self._preview_paths or not os.path.isfile(path):
            return
        self._preview_paths.append(path)
        if getattr(self, "preview_empty", None) is not None:
            try:
                self.preview_empty.grid_forget()
            except Exception:
                pass
            self.preview_empty = None
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        cell = tk.Frame(self.preview_grid, bg=COLORS["card"],
                        highlightthickness=1, highlightbackground=COLORS["border"])
        box = tk.Frame(cell, bg=COLORS["card"])
        box.pack(padx=6, pady=(6, 0))
        box.pack_propagate(False)
        box.configure(width=PREVIEW_TW + 12, height=PREVIEW_TH + 8)
        tk.Label(box, text="〔图〕", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 20)).place(relx=0.5, rely=0.42, anchor="center")
        try:
            rel = os.path.relpath(path, OUT_DIR)
        except Exception:
            rel = os.path.basename(path)
        if len(rel) > 46:
            rel = rel[:22] + "…" + rel[-22:]
        fn = tk.Label(cell, text=rel + f"  ({ext.upper()})", bg=COLORS["card"],
                      fg=COLORS["muted"], font=(FONT, 8), cursor="hand2")
        fn.pack(padx=6, pady=(4, 6))
        tip = tk.Label(cell, text="该格式无法直接预览，单击用系统程序打开",
                       bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 7))
        tip.pack(padx=6, pady=(0, 6))
        def _open(e=None, p=path):
            try:
                os.startfile(p)
            except Exception:
                pass
        for w in (cell, box, fn, tip):
            w.bind("<Button-1>", _open)

    def _preview_extract(self, line):
        """从一行日志里抠出『真实存在的图片路径』，没有返回 None。"""
        for m in self._png_re.finditer(line):
            tok = m.group(0)
            if os.path.exists(tok):
                return tok
        return None

    def _preview_drain(self):
        """把队列里攒下的图片路径加进预览网格。

        每次回调最多加 6 张：批量出图（如 94 张）时分批刷新，
        单次回调保持轻量，避免主线程卡顿触发"Python 未响应"。
        剩余图片由 _pump 的下一个 120ms 周期继续处理。
        """
        for _ in range(6):
            try:
                path = self.preview_q.get_nowait()
            except queue.Empty:
                return
            self._preview_add(path)

    def _preview_relayout(self):
        """按画布宽度重排卡片列数（2~4 列）并把网格在画布里水平居中。"""
        cv = getattr(self, "preview_canvas", None)
        grid = getattr(self, "preview_grid", None)
        if cv is None or grid is None:
            return
        try:
            grid.update_idletasks()
            cw = cv.winfo_width()
            colw = PREVIEW_TW + 12 + SP["s"] * 2 + 2   # 盒宽 + 卡片内边距 + 描边
            ncols = max(2, min(4, (cw - SP["s"] * 2) // colw)) if cw > 60 else 2
            cells = getattr(self, "preview_cells", [])
            if ncols != getattr(self, "_preview_ncols", 0):
                self._preview_ncols = ncols
                for c in range(ncols):
                    grid.columnconfigure(c, weight=1, uniform="pvcol")
            for i, cell in enumerate(cells):
                r, c = divmod(i, ncols)
                cell.grid(row=r, column=c, padx=SP["s"], pady=SP["s"], sticky="n")
            w = grid.winfo_reqwidth()
            cv.coords(self._grid_win, max(0, (cw - w) // 2), 0)
            cv.configure(scrollregion=cv.bbox("all"))
        except Exception:
            pass

    def _preview_clear(self):
        for w in self.preview_grid.winfo_children():
            w.destroy()
        self._preview_paths.clear()
        self._preview_imgs.clear()
        self.preview_cells = []
        self.preview_empty = None
        self._preview_ensure_empty()
        self._preview_relayout()
        self._preview_update_hint()

    def _preview_ensure_empty(self):
        """没有图时显示居中的空状态提示。"""
        if self._preview_paths or self.preview_empty is not None:
            return
        self.preview_empty = tk.Label(
            self.preview_grid,
            text="还没有图\n\n点『Python 出图』或『刷新预览』后，\n"
                 "输出目录里的所有结果图会显示在这里\n（单击缩略图用系统看图器打开）",
            bg=COLORS["bg"], fg=COLORS["muted"], font=(FONT, 10), justify="center")
        self.preview_empty.grid(row=0, column=0, columnspan=4, pady=60)

    def _list_out_pngs(self):
        """返回输出目录（含子目录）里所有图片路径的集合。"""
        s = set()
        if os.path.isdir(OUT_DIR):
            for root, _, files in os.walk(OUT_DIR):
                for fn in files:
                    if fn.lower().endswith((".png", ".jpg", ".jpeg", ".svg", ".pdf")):
                        s.add(os.path.join(root, fn))
        return s

    def _preview_scan_dir(self):
        """把输出目录里所有图片都排进预览队列（兜底用，保证不漏）。
        按修改时间倒序：最新的排最前。
        只入队、由 _pump 分批加载，避免几十张图一次全载卡住主线程。"""
        paths = sorted(self._list_out_pngs(),
                       key=lambda p: os.path.getmtime(p), reverse=True)
        # 清掉队列里可能残留的旧路径，避免排队重复
        try:
            while True:
                self.preview_q.get_nowait()
        except queue.Empty:
            pass
        for p in paths:
            self.preview_q.put(p)

    def _preview_refresh(self):
        """清空后重新加载输出目录里所有图（不依赖本次出图），按最新优先。"""
        self._preview_clear()
        self._preview_scan_dir()
        try:
            self.preview_canvas.yview_moveto(0)
        except Exception:
            pass

    def _preview_update_hint(self):
        n = len(self._preview_paths)
        if n == 0:
            self.preview_hint.configure(
                text="还没有图 · 出图后自动显示，最新优先")
        else:
            self.preview_hint.configure(
                text=f"共 {n} 张 · 最新优先 · 单击用系统看图器打开")

    # ---------- 站名下拉框 ----------
    def _refresh_station_values(self):
        """根据『只看已建档』复选框切换下拉框候选"""
        if self.archived_only.get():
            self.st_cb["values"] = sorted(self.archived)
        else:
            self.st_cb["values"] = self.all_stations

    def _on_station_change(self, event=None):
        """站名变化时提示该站是否已建停机档案（突出内容展示）"""
        st = self.st_var.get().strip().upper()
        if not st:
            self.st_tip.configure(text="")
        elif st in self.archived:
            self.st_tip.configure(text="✓ 已有停机档案", foreground=COLORS["ok_d"])
        elif self.all_stations and st not in self.all_stations:
            self.st_tip.configure(text="? 清单里没有", foreground=COLORS["err"])
        else:
            self.st_tip.configure(text="○ 未建档", foreground=COLORS["muted"])

    # ---------- 检索预热（后台偷偷读目录，点「检索」时直接走缓存）----------
    def _schedule_warm(self, *_):
        """年 / 年积日一改就排一个后台预热，延迟 0.6 秒执行（防边打字边发请求）"""
        if fetcher is None or not hasattr(fetcher, "warm_up"):
            return
        try:
            if getattr(self, "_warm_job", None):
                self.root.after_cancel(self._warm_job)
        except Exception:
            pass
        self._warm_job = self.root.after(600, self._run_warm)

    def _run_warm(self):
        """把这一天的 BKG 目录页拉进本地缓存；已有缓存时会马上返回，不打扰"""
        if fetcher is None:
            return
        yr, doy = self.yr_var.get().strip(), self.doy_var.get().strip()
        try:
            int(yr)
            int(doy)
        except ValueError:
            return

        def _w():
            try:
                n = fetcher.warm_up(yr, doy)
            except Exception:
                n = 0
            if n:
                self._enqueue_dlog(f"（后台已预读 {yr} 年第 {doy} 天的 BKG 目录，"
                                   f"点『检索』会直接走本地缓存）", "info")

        threading.Thread(target=_w, daemon=True).start()

    def _status_watch(self, *_):
        """状态栏彩点：一眼看出当前是空闲/运行/完成/出错"""
        t = self.status_var.get()
        if "正在运行" in t:
            col = COLORS["warn"]
        elif "完成" in t:
            col = COLORS["ok"]
        elif "失败" in t or "异常" in t:
            col = COLORS["err"]
        elif "停止" in t:
            col = COLORS["warn"]
        else:
            col = "#9CA3AF"
        self.dot.itemconfigure(self.dot_circle, fill=col)

    # ---------- 进度条 ----------
    def _progress(self, pct=None, text=None):
        """更新状态栏进度条。pct=0~100；pct=None 表示无法算进度（只更新文字）。"""
        try:
            if pct is None:
                self.dbar_txt.configure(text=text or "")
            else:
                v = max(0.0, min(100.0, float(pct)))
                self.dbar.configure(mode="determinate", value=v)
                self.dbar_txt.configure(
                    text=f"{v:.0f}%" + (f" · {text}" if text else ""))
        except Exception:
            pass

    def _progress_reset(self, text=""):
        """任务开始：进度归零，不确定滚动条跑起来。"""
        try:
            self.dbar.configure(value=0)
        except Exception:
            pass
        self.dbar_txt.configure(text=text)
        try:
            self.pbar.start(12)
        except Exception:
            pass

    def _progress_done(self, text="完成"):
        """任务结束：进度 100%，停掉滚动条。"""
        try:
            self.pbar.stop()
        except Exception:
            pass
        self._progress(100.0, text)

    def _progress_scan(self, line):
        """从一行日志里找进度信息：优先 `xx%`，其次 `a/b` 计数。找不到就不动。"""
        if not line:
            return
        m = re.search(r"(\d{1,3}(?:\.\d+)?)\s*%", line)
        if m:
            try:
                v = float(m.group(1))
            except ValueError:
                return
            if 0.0 <= v <= 100.0:
                self._progress(v)
                return
        m = re.search(r"(?<![\d:.])(\d{1,6})\s*/\s*(\d{1,6})(?![\d:.])", line)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if b >= 2 and 0 <= a <= b:      # 排除 2025/081 这类"大/小"的日期
                self._progress(a * 100.0 / b, f"{a}/{b}")

    def _progress_dl(self, text):
        """下载日志里抓进度：『并发下载 N 个文件』定总数，每个『✓ 文件』+1。"""
        if "并发下载" in text:
            m = re.search(r"并发下载\s*(\d+)\s*个文件", text)
            if m:
                self._dl_total = int(m.group(1))
                self._dl_done = 0
                self._progress(0.0, f"0/{self._dl_total} 文件")
            return
        if self._dl_total and text.lstrip().startswith("✓"):
            self._dl_done = min(self._dl_done + 1, self._dl_total)
            self._progress(self._dl_done * 100.0 / self._dl_total,
                           f"{self._dl_done}/{self._dl_total} 文件")

    # ---------- 设置记忆 ----------
    def _load_settings(self):
        """读上次的设置（文件坏了就当没有，不影响启动）"""
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_settings(self):
        s = dict(exe=self.exe_var.get(), data=self.data_var.get(),
                 cfg=self.cfg_var.get(), enc=self.enc_var.get(),
                 station=self.st_var.get().strip().upper(),
                 year=self.yr_var.get(), doy=self.doy_var.get(),
                 doy2=self.doy2_var.get(), outdir=self.out_var.get(),
                 auto_plot=self.auto_plot.get(),
                 auto_scroll=self.auto_scroll.get(),
                 log_terse=self.log_terse.get(),
                 multi_day=self.multi_day.get(),
                 rtkbin=self.rtk_var.get(),
                 geometry=self.root.geometry(), tab=self.nb.index(self.nb.select()))
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(s, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _on_close(self):
        self._save_settings()
        self.root.destroy()

    def _load_defaults(self):
        s = self.settings
        self.exe_var.set(s.get("exe") or (DEFAULT_EXE if os.path.isfile(DEFAULT_EXE) else ""))
        self.data_var.set(s.get("data") or (DEFAULT_DATA if os.path.isdir(DEFAULT_DATA) else ""))
        if s.get("enc"):
            self.enc_var.set(s["enc"])
        for key, var in (("station", self.st_var), ("year", self.yr_var),
                         ("doy", self.doy_var), ("doy2", self.doy2_var),
                         ("outdir", self.out_var)):
            if s.get(key):
                var.set(s[key])
        self.refresh_cfg()
        # 配置方案优先用上次选的那个（还在列表里才生效）
        if s.get("cfg") and s["cfg"] in list(self.cmb["values"]):
            self.cfg_var.set(s["cfg"])
        if not self.exe_var.get():
            self._say("没找到主程序，请手动浏览选择 GREAT_PVT.exe", "err")
        if not self.data_var.get():
            self._say("没找到样例数据目录，请手动浏览选择", "err")
        self._say("上次填的路径 / 站名已自动恢复（关窗口时会再记一次）。", "info")

    # ---------- 小工具 ----------
    @staticmethod
    def _doy_to_date(year, doy):
        """年积日 → 日期，返回 '2025-03-22 周六'，算不出来返回空串"""
        try:
            d = dt.date(int(year), 1, 1) + dt.timedelta(days=int(doy) - 1)
            return d.strftime("%Y-%m-%d") + " " + "周一周二周三周四周五周六周日"[
                d.weekday() * 2: d.weekday() * 2 + 2]
        except Exception:
            return ""

    def _update_date_hint(self, *_):
        txt = self._doy_to_date(self.yr_var.get(), self.doy_var.get())
        self.date_hint.configure(text=("= " + txt) if txt else "")

    def edit_cfg(self):
        """用系统默认程序打开选中的 xml，方便手改参数"""
        d, cfg = self.data_var.get(), self.cfg_var.get()
        if not cfg:
            messagebox.showinfo("没选配置", "先在上面选一个配置方案。")
            return
        p = os.path.join(d, "xml", cfg)
        if not os.path.isfile(p):
            p = os.path.join(d, cfg)
        if os.path.isfile(p):
            os.startfile(p)
            self._say(f"已用默认程序打开：{p}", "info")
        else:
            messagebox.showerror("找不到文件", f"没找到：\n{p}")

    # ---------- 可视化参数编辑面板（P0-3）----------
    def open_param_panel(self):
        """打开一个参数编辑弹窗：把 XML 里最常改的几项做成控件，
        改完点保存回写 XML（用正则替换，保持 GREAT 需要的原始格式）。
        """
        d, cfg = self.data_var.get(), self.cfg_var.get()
        if not cfg:
            messagebox.showinfo("没选配置", "先在上面选一个配置方案。")
            return
        p = os.path.join(d, "xml", cfg)
        if not os.path.isfile(p):
            p = os.path.join(d, cfg)
        if not os.path.isfile(p):
            messagebox.showerror("找不到文件", f"没找到：\n{p}")
            return

        try:
            text = open(p, encoding="utf-8").read()
        except Exception as e:
            messagebox.showerror("读取失败", str(e))
            return

        def grab(tag):
            m = re.search(rf"<{tag}>\s*(.*?)\s*</{tag}>", text, re.S)
            return m.group(1).strip() if m else ""

        win = tk.Toplevel(self.root)
        win.title(f"参数编辑 · {os.path.basename(p)}")
        win.configure(bg=COLORS["bg"])
        win.geometry("500x540")
        win.transient(self.root)
        win.grab_set()

        hint = tk.Label(win, text="只改最常用的几项，其余参数保留在 XML 里。点【保存】回写。",
                        bg=COLORS["bg"], fg=COLORS["muted"], font=(FONT, 9))
        hint.pack(anchor="w", padx=SP["l"], pady=(SP["m"], 0))

        body = tk.Frame(win, bg=COLORS["bg"])
        body.pack(fill=tk.BOTH, expand=True, padx=SP["l"], pady=SP["m"])

        def row(label, widget, row_i):
            lab = tk.Label(body, text=label, bg=COLORS["bg"], fg=COLORS["text"], font=(FONT, 9))
            lab.grid(row=row_i, column=0, sticky="e", padx=(0, SP["m"]), pady=SP["s"])
            widget.grid(row=row_i, column=1, sticky="ew", pady=SP["s"])
            return widget

        # 系统组合
        sys_def = grab("sys").split()
        sys_cb = ttk.Combobox(body, state="readonly", values=[
            "GPS", "GPS GAL", "GPS GAL BDS", "GPS GLO", "GPS GAL BDS GLO",
            "GPS GAL BDS GLO QZS", "GAL", "BDS"])
        sys_cb.set(" ".join(sys_def) if sys_def else "GPS GAL BDS")
        row("卫星系统", sys_cb, 0)

        # 截止高度角
        tel_var = tk.StringVar(value=grab("minimum_elev") or "7")
        tel = ttk.Scale(body, from_=0, to=30, orient="horizontal")
        tel.set(float(grab("minimum_elev") or 7))
        tel_lab = tk.Label(body, text=f"{grab('minimum_elev') or 7}°", bg=COLORS["bg"],
                           fg=COLORS["primary"], font=(FONT, 9))
        tel_lab.grid(row=1, column=2, sticky="w", padx=(SP["s"], 0))
        def _tel_chg(_):
            tel_lab.config(text=f"{int(tel.get())}°")
        tel.config(command=_tel_chg)
        row("截止高度角", tel, 1)

        # 模糊度固定
        fix_cb = ttk.Combobox(body, state="readonly", values=["SEARCH", "OFF", "FIX_AND_HOLD"])
        fm = grab("fix_mode") or "SEARCH"
        fix_cb.set(fm if fm.upper() in ("SEARCH", "OFF", "FIX_AND_HOLD") else "SEARCH")
        row("模糊度固定", fix_cb, 2)

        # 电离层开关
        iono_cb = ttk.Combobox(body, state="readonly", values=["true", "false"])
        iono_cb.set((grab("iono") or "true").lower())
        row("电离层改正", iono_cb, 3)

        # 对流层模型
        tropo_cb = ttk.Combobox(body, state="readonly",
                                values=["saastamoinen", "nif", "vmf1", "shab"])
        tropo_cb.set(grab("tropo_model") or "saastamoinen")
        row("对流层模型", tropo_cb, 4)

        # 采样间隔
        int_cb = ttk.Combobox(body, state="readonly", values=["5", "10", "15", "30", "60"])
        int_cb.set(grab("int") or "30")
        row("采样间隔 / s", int_cb, 5)

        # 固定阈值 Ratio
        ratio_cb = ttk.Combobox(body, state="readonly", values=["2.0", "3.0", "1.5", "2.5"])
        ratio_cb.set(grab("ratio") or "2.0")
        row("模糊度阈值 R", ratio_cb, 6)

        bottom = tk.Frame(win, bg=COLORS["bg"])
        bottom.pack(fill=tk.X, padx=SP["l"], pady=(0, SP["l"]))

        def do_save():
            def repl(tag, newval):
                nonlocal text
                pat = re.compile(rf"(<{tag}>\s*)(.*?)(\s*</{tag}>)", re.S)
                m = pat.search(text)
                if m:
                    text = text[:m.start()] + m.group(1) + newval + m.group(3) + text[m.end():]
            # 逐个回写
            repl("sys", " " + sys_cb.get().strip() + " ")
            repl("minimum_elev", str(int(tel.get())))
            repl("fix_mode", " " + fix_cb.get().strip() + " ")
            repl("iono", " " + iono_cb.get().strip() + " ")
            repl("tropo_model", " " + tropo_cb.get().strip() + " ")
            repl("int", " " + int_cb.get().strip() + " ")
            repl("ratio", " " + ratio_cb.get().strip() + " ")
            try:
                with open(p, "w", encoding="utf-8") as f:
                    f.write(text)
                self._say(f"参数已保存回：{os.path.basename(p)}", "ok")
                self.status_var.set(f"参数已保存 · {os.path.basename(p)}")
                win.destroy()
            except Exception as e:
                messagebox.showerror("保存失败", str(e))

        tk.Button(bottom, text="保存并关闭", command=do_save,
                  bg=COLORS["primary"], fg="white", relief="flat",
                  font=(FONT, 9, "bold"), padx=SP["l"], pady=SP["xs"]).pack(side=tk.LEFT)
        tk.Button(bottom, text="取消", command=win.destroy,
                  bg=COLORS["bg"], fg=COLORS["muted"], relief="flat",
                  font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["m"], 0))
        tk.Button(bottom, text="用记事本打开", command=lambda: (win.destroy(), self.edit_cfg()),
                  bg=COLORS["bg"], fg=COLORS["primary"], relief="flat",
                  font=(FONT, 9)).pack(side=tk.RIGHT)

    def export_log(self):
        """把运行日志存成 txt，方便写论文时贴错误、给老师看"""
        txt = self.log.get("1.0", tk.END).strip()
        if not txt:
            messagebox.showinfo("日志是空的", "还没有日志内容可导出。")
            return
        stamp = time.strftime("%Y%m%d_%H%M%S")
        p = filedialog.asksaveasfilename(
            title="导出运行日志", defaultextension=".txt",
            initialfile=f"GREAT-PVT日志_{stamp}.txt",
            filetypes=[("文本文件", "*.txt"), ("所有文件", "*.*")])
        if not p:
            return
        try:
            with open(p, "w", encoding="utf-8") as f:
                f.write(txt)
            self._say(f"日志已导出：{p}", "ok")
            self.status_var.set(f"日志已导出 · {os.path.basename(p)}")
        except Exception as e:
            messagebox.showerror("导出失败", str(e))

    def _pick_out(self):
        d = filedialog.askdirectory(title="选择数据输出目录",
                                    initialdir=self.out_var.get() or BASE)
        if d:
            self.out_var.set(d)

    # ---------- 解算页：路径选择 ----------
    def pick_exe(self):
        p = filedialog.askopenfilename(
            title="选择 GREAT_PVT.exe", filetypes=[("可执行程序", "*.exe"), ("所有文件", "*.*")])
        if p:
            self.exe_var.set(p)

    def pick_data(self):
        d = filedialog.askdirectory(title="选择数据目录（含 xml、obs、result 的那个）")
        if d:
            self.data_var.set(d)
            self.refresh_cfg()

    def refresh_cfg(self):
        d = self.data_var.get()
        xml_dir = os.path.join(d, "xml")
        if not os.path.isdir(xml_dir):
            xml_dir = d
        try:
            files = sorted(f for f in os.listdir(xml_dir) if f.lower().endswith(".xml"))
        except Exception:
            files = []
        self.cmb["values"] = files
        if files:
            pick = next((f for f in files if "static" in f.lower() and "DF_Fixed" in f), files[0])
            self.cfg_var.set(pick)
            self._say(f"已扫描到 {len(files)} 个配置文件，当前选择：{pick}", "info")
        else:
            self.cfg_var.set("")
            self._say("该目录下没找到 xml 配置文件，请检查数据目录是否正确", "err")

    # ---------- 日志全屏放大 ----------
    def _open_log_zoom(self, kind):
        """把运行日志 / 下载日志放大到全屏窗口显示（内容实时同步）。

        kind: "run"=解算运行日志, "dl"=数据下载日志
        再点一次同按钮、或按 Esc / F11 / 双击窗口，退出全屏。
        """
        old = self._log_zoom.get(kind)
        if old is not None and old["win"].winfo_exists():
            old["win"].lift()
            old["win"].focus_force()
            return

        src = self.log if kind == "run" else self.dlog
        title = "运行日志" if kind == "run" else "下载日志"
        win = tk.Toplevel(self.root)
        win.title(f"{title} · 全屏（Esc / F11 退出）")
        win.configure(bg=COLORS["bg"])
        win.transient(self.root)

        # 顶部小工具条
        tb = tk.Frame(win, bg=COLORS["card"])
        tb.pack(fill=tk.X)
        tk.Label(tb, text=f"⛶ {title}（全屏）", bg=COLORS["card"], fg=COLORS["text"],
                 font=(FONT, 10, "bold")).pack(side=tk.LEFT, padx=SP["l"], pady=SP["s"])
        RButton(tb, "退出全屏", lambda: self._zoom_toggle_fs(kind), kind="ghost"
                ).pack(side=tk.RIGHT, padx=(0, SP["s"]))
        RButton(tb, "关闭", lambda: self._close_log_zoom(kind), kind="ghost"
                ).pack(side=tk.RIGHT, padx=(0, SP["s"]))

        txt = scrolledtext.ScrolledText(
            win, wrap=tk.NONE if kind == "run" else tk.WORD,
            font=(FONT, self._zoom_font), bg=COLORS["card"], fg=COLORS["text"],
            insertbackground=COLORS["text"], relief="flat", borderwidth=0,
            highlightthickness=1, highlightbackground=COLORS["border"])
        txt.pack(fill=tk.BOTH, expand=True, padx=SP["l"], pady=(0, SP["s"]))
        for t, col in (("err", COLORS["err"]), ("ok", COLORS["ok"]),
                       ("info", COLORS["primary"]), ("warn", COLORS["warn"])):
            txt.tag_config(t, foreground=col)
        # 把已有内容拷过来（末尾多余空行去掉）
        body = src.get("1.0", tk.END)
        txt.insert("1.0", body.rstrip("\n"))
        txt.configure(state=tk.DISABLED)      # 只读，避免误改
        txt.see(tk.END)

        # 底部工具条：字号 / 复制 / 清空 / 自动滚屏
        bb = tk.Frame(win, bg=COLORS["bg"])
        bb.pack(fill=tk.X, padx=SP["l"], pady=(0, SP["m"]))
        RButton(bb, "A-", lambda: self._zoom_font_delta(kind, -1), kind="ghost"
                ).pack(side=tk.LEFT)
        RButton(bb, "A+", lambda: self._zoom_font_delta(kind, +1), kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        RButton(bb, "复制全部", lambda: self._zoom_copy(kind), kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        RButton(bb, "清空", lambda: self._zoom_clear(kind), kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        RButton(bb, "导出 txt", lambda: self._zoom_export(kind), kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        zauto = tk.BooleanVar(value=True)
        CCheck(bb, text="自动滚屏", variable=zauto).pack(side=tk.LEFT, padx=(SP["l"], 0))
        tk.Label(bb, text="Esc / F11 切换全屏，双击也退出", bg=COLORS["bg"],
                 fg=COLORS["muted"], font=(FONT, 8)).pack(side=tk.RIGHT)

        self._log_zoom[kind] = dict(win=win, txt=txt, auto=zauto, full=True)
        # 全屏 / 退出全屏的快捷键
        win.bind("<Escape>", lambda e: self._close_log_zoom(kind))
        win.bind("<F11>", lambda e: self._zoom_toggle_fs(kind))
        win.bind("<Double-Button-1>", lambda e: self._zoom_toggle_fs(kind))
        win.protocol("WM_DELETE_WINDOW", lambda: self._close_log_zoom(kind))
        try:
            win.attributes("-fullscreen", True)
        except Exception:
            win.state("zoomed")

    def _zoom_toggle_fs(self, kind):
        z = self._log_zoom.get(kind)
        if not z or not z["win"].winfo_exists():
            return
        z["full"] = not z.get("full", True)
        try:
            z["win"].attributes("-fullscreen", z["full"])
        except Exception:
            z["win"].state("zoomed" if z["full"] else "normal")

    def _close_log_zoom(self, kind):
        z = self._log_zoom.get(kind)
        if z and z["win"].winfo_exists():
            try:
                z["win"].destroy()
            except Exception:
                pass
        self._log_zoom[kind] = None

    def _zoom_font_delta(self, kind, delta):
        z = self._log_zoom.get(kind)
        if not z or not z["win"].winfo_exists():
            return
        self._zoom_font = max(8, min(28, self._zoom_font + delta))
        z["txt"].configure(font=(FONT, self._zoom_font))

    def _zoom_copy(self, kind):
        z = self._log_zoom.get(kind)
        if not z or not z["win"].winfo_exists():
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(z["txt"].get("1.0", tk.END))
        except Exception:
            pass

    def _zoom_clear(self, kind):
        """清空放大窗口，同时清空源日志（两边保持一致）。"""
        z = self._log_zoom.get(kind)
        if z and z["win"].winfo_exists():
            z["txt"].configure(state=tk.NORMAL)
            z["txt"].delete("1.0", tk.END)
            z["txt"].configure(state=tk.DISABLED)
        try:
            (self.log if kind == "run" else self.dlog).delete("1.0", tk.END)
        except Exception:
            pass

    def _zoom_export(self, kind):
        z = self._log_zoom.get(kind)
        if not z or not z["win"].winfo_exists():
            return
        p = filedialog.asksaveasfilename(
            title="导出日志", defaultextension=".txt",
            initialfile=f"{'运行日志' if kind == 'run' else '下载日志'}_"
                        f"{dt.datetime.now():%Y%m%d_%H%M%S}.txt",
            filetypes=[("文本", "*.txt"), ("All", "*.*")])
        if not p:
            return
        try:
            with open(p, "w", encoding="utf-8") as f:
                f.write(z["txt"].get("1.0", tk.END))
            self._say(f"日志已导出：{p}", "ok")
        except Exception as e:
            messagebox.showerror("导出失败", str(e))

    def _zoom_append(self, kind, text, tag=None):
        """源日志新增一行时，同步追加到打开着的放大窗口（同样智能滚屏+限长）。"""
        z = self._log_zoom.get(kind)
        if not z or not z["win"].winfo_exists():
            return
        try:
            z["txt"].configure(state=tk.NORMAL)
            try:
                z_at_bottom = z["txt"].yview()[1] > 0.995
            except Exception:
                z_at_bottom = True
            z["txt"].insert(tk.END, text + "\n", tag)
            if z["auto"].get() and z_at_bottom:
                z["txt"].see(tk.END)
            z["txt"].configure(state=tk.DISABLED)
            z["n"] = z.get("n", 0) + 1
            if z["n"] % 2000 == 0:
                self._trim_log(z["txt"])
        except Exception:
            pass

    # ---------- 解算页：日志 ----------
    def _say(self, text, tag=None):
        # 智能滚屏：只有本来就在底部时才跟随，用户往上翻了就不拽回。
        # 否则自动滚屏每 120ms 拉底一次，和手动滚动打架（表现为"没法上下滚动查看"）。
        try:
            at_bottom = self.log.yview()[1] > 0.995
        except Exception:
            at_bottom = True
        self.log.insert(tk.END, text + "\n", tag)
        if at_bottom:
            self._need_log_scroll = True   # 由 _pump 统一滚动，避免高峰期每行都重绘
        self._zoom_append("run", text, tag)
        # 日志限长：解算日志动辄上万行，Tk Text 无限膨胀会把界面撑卡
        self._log_n = getattr(self, "_log_n", 0) + 1
        if self._log_n % 2000 == 0:
            self._trim_log(self.log)

    def _trim_log(self, widget, keep=2000, limit=3000):
        """日志超过 limit 行时删掉最旧的，只保留最近 keep 行（防 Text 撑爆卡界面）。"""
        try:
            total = int(widget.index("end-1c").split(".")[0])
            if total > limit:
                widget.delete("1.0", f"{total - keep}.0")
        except Exception:
            pass

    def _say_batch(self, text):
        """批量处理专属实时日志框（不抢占主日志区，限长防卡）。"""
        w = getattr(self, "b_log", None)
        if w is None:
            return
        try:
            w.config(state=tk.NORMAL)
            w.insert(tk.END, text + "\n")
            self.b_log_n = getattr(self, "b_log_n", 0) + 1
            if self.b_log_n % 2000 == 0:
                self._trim_log(w)
            w.see(tk.END)
            w.config(state=tk.DISABLED)
        except Exception:
            pass

    def clear_log(self):
        self.log.delete("1.0", tk.END)
        z = self._log_zoom.get("run")
        if z and z["win"].winfo_exists():
            z["txt"].configure(state=tk.NORMAL)
            z["txt"].delete("1.0", tk.END)
            z["txt"].configure(state=tk.DISABLED)

    # ---------- 数据下载页：日志 ----------
    def _dlog(self, text, tag=None):
        self.dlog.insert(tk.END, text + "\n", tag)
        self.dlog.see(tk.END)
        self._zoom_append("dl", text, tag)
        try:
            self._progress_dl(text)      # 抓"下载了几个文件"推进度条
        except Exception:
            pass

    # ---------- 通用：后台跑命令并实时回显 ----------
    def _start(self, cmd, cwd, title):
        if self.running:
            messagebox.showinfo("忙", "有任务正在运行，请先停止或等它结束。")
            return
        self.line_count = 0
        self._say("=" * 72)
        self._say(f"[{time.strftime('%H:%M:%S')}] {title}")
        self._say(f"工作目录：{cwd}")
        self._say(f"命令：{' '.join(cmd)}")
        self._say("=" * 72)

        enc = self.enc_var.get() or "utf-8"
        # 让 Python 子进程（ppp_analysis.py 等）的输出编码与 GUI 解码编码一致，
        # 否则 Windows 管道下子进程默认 GBK、GUI 按 utf-8 读 → 日志中文全是乱码。
        # （GREAT_PVT.exe 等原生产物是 ASCII 日志，不受该变量影响）
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = enc
        try:
            self.proc = subprocess.Popen(
                cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding=enc, errors="replace", bufsize=1, env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as e:
            self._say(f"启动失败：{e}", "err")
            self.status_var.set("启动失败")
            return

        self.running = True
        self.start_ts = time.time()
        self.last_log_ts = time.time()
        self.btn_run.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL)
        self.status_var.set("正在运行…")
        self._progress_reset()                 # 进度条归零、滚动条开跑
        self.worker = threading.Thread(target=self._reader, daemon=True)
        self.worker.start()

    def _start_inline(self, fn, cwd, title, argv_desc=None):
        """
        同进程跑一段 Python 函数（不走子进程）。

        打包成 exe 后机器上不一定有 Python，subprocess 那条路会失效，
        所以给纯 Python 的功能（如高度角/方位角）留一条"直接 import 进来跑"的路。
        日志回显、进度条、结束收尾（_finish）都复用子进程那套，界面表现完全一致。

        fn 形如 func(q)：把要显示的行 q.put(字符串)，最后 return 退出码。
        """
        if self.running:
            messagebox.showinfo("忙", "有任务正在运行，请先停止或等它结束。")
            return
        self.proc = None
        self.line_count = 0
        self._say("=" * 72)
        self._say(f"[{time.strftime('%H:%M:%S')}] {title}")
        self._say(f"工作目录：{cwd}")
        if argv_desc:
            self._say(f"参数：{argv_desc}")
        self._say("（同进程执行，无需外部 Python）")
        self._say("=" * 72)

        self.running = True
        self.start_ts = time.time()
        self.last_log_ts = time.time()
        self.btn_run.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.DISABLED)   # 同进程任务没法中途掐断
        self.status_var.set("正在运行…")
        self._progress_reset()

        def runner():
            rc = 0
            try:
                rc = fn(self.q)
            except Exception:
                for line in traceback.format_exc().splitlines():
                    self.q.put(line)
                rc = 1
            self.q.put(("__DONE__", rc))

        self.worker = threading.Thread(target=runner, daemon=True)
        self.worker.start()

    def _reader(self):
        dropped = 0
        try:
            for line in iter(self.proc.stdout.readline, ""):
                # GREAT 解算高峰期每秒数百行（每历元每卫星一行），实测 45 秒 2.2 万行。
                # 全塞进队列会让主线程插入日志时被拖死（表现为"Python 未响应"），
                # 所以队列积压过多时直接丢弃，结束前统一提示省略了多少行。
                if self.q.qsize() > 3000:
                    dropped += 1
                    if dropped % 20000 == 0:
                        self.q.put(f"... 日志刷新过快，已省略 {dropped} 行（解算照常进行）")
                    continue
                self.q.put(line.rstrip("\r\n"))
            self.proc.stdout.close()
        except Exception as e:
            self.q.put(f"[读取日志出错] {e}")
        if dropped:
            self.q.put(f"... 本次共省略 {dropped} 行刷屏日志（解算不受影响）")
        rc = self.proc.wait()
        self.q.put(("__DONE__", rc))

    # GREAT 解算期占日志总量 93% 的刷屏行（每历元每卫星的剔除信息），无诊断价值
    # 只拦真正把界面拖垮的卫星剔除刷屏行（占日志 90% 以上）。
    # 以下几类按用户要求保留，便于观察解算过程：
    #   "ZIM2 2025-03-22 23:18:30[GPS] Q = 2 97.2%"        （每历元质量输出）
    #   "> :AMB will be removed! For Sat PRN G04 ..."       （末历元模糊度收尾）
    #   "> ZIM2 epoch ... skipped (@norcff not calculated)" （历元跳过提示）
    SPAM_KEYS = ("_check_sat", "_cmp_sat_info", "prepareData",
                 "no phase double bands", "due to low elevation angle")

    def _is_spam(self, line):
        """判断是否为解算期的高频刷屏行（可在界面上取消精简看全部）。"""
        return any(k in line for k in self.SPAM_KEYS)

    def _pump(self):
        try:
            n = 0
            while n < 400:            # 每轮最多处理 400 行，单次回调有界，不拖死主线程
                item = self.q.get_nowait()
                n += 1
                if isinstance(item, tuple) and item[0] == "__DONE__":
                    self._finish(item[1])
                elif isinstance(item, tuple) and item[0] == "__BATCH_PROGRESS__":
                    self._batch_progress(*item[1:])
                elif isinstance(item, tuple) and item[0] == "__BATCH_DONE__":
                    self._batch_done(*item[1:])
                elif isinstance(item, tuple) and item[0] == "__BATCH_LOG__":
                    self._say_batch(item[1])
                elif isinstance(item, tuple) and item[0] == "__BDL_PROGRESS__":
                    self._bdl_progress(*item[1:])
                elif isinstance(item, tuple) and item[0] == "__BDL_DONE__":
                    self._bdl_done(*item[1:])
                else:
                    if getattr(self, "log_terse", None) and self.log_terse.get() \
                            and self._is_spam(item):
                        self._spam_n = getattr(self, "_spam_n", 0) + 1
                        if self._spam_n % 5000 == 0:
                            self._say(f"... 已精简 {self._spam_n} 行刷屏日志"
                                      f"（取消『精简刷屏日志』可看全部）")
                        continue
                    self.line_count += 1
                    self.last_log_ts = time.time()
                    tag = None
                    low = item.lower()
                    if "[e]" in low or "error" in low or "失败" in item or "not defined" in low:
                        tag = "err"
                    elif "fixed" in low or "成功" in item:
                        tag = "ok"
                    self._say(item, tag)
                    # 从日志里找百分比 / a/b 计数 → 更新状态栏进度条
                    self._progress_scan(item)
                    # 出图任务：把日志里出现的图片路径实时加进预览网格
                    p = self._preview_extract(item)
                    if p:
                        self.preview_q.put(p)
        except queue.Empty:
            pass
        # 这一批日志统一滚动一次（每行都 see 会造成高峰期界面卡顿）
        if getattr(self, "_need_log_scroll", False) and self.auto_scroll.get():
            self.log.see(tk.END)
            self._need_log_scroll = False
        self._preview_drain()   # 主线程把攒下的图片路径刷新成缩略图
        # 运行心跳：显示已运行时长 + 距最后一条日志多久，
        # 用于区分"GREAT 在安静地滤波解算"和"程序真挂了"
        if self.running:
            now = time.time()
            elapsed = int(now - getattr(self, "start_ts", now))
            quiet = int(now - getattr(self, "last_log_ts", now))
            self.status_var.set(f"正在运行… 已 {elapsed//60}分{elapsed%60:02d}秒"
                                f" · 最后日志 {quiet} 秒前")
        # 数据下载页日志（线程安全，通过 dq 回主线程）
        try:
            while True:
                item = self.dq.get_nowait()
                if isinstance(item, tuple):
                    self._dlog(item[1], item[0])
                else:
                    self._dlog(item)
        except queue.Empty:
            pass
        self.root.after(120, self._pump)

    def _finish(self, rc):
        self._progress_done(f"{self.line_count} 行")
        dur = time.time() - self.start_ts
        self.running = False
        self.proc = None
        self.btn_run.config(state=tk.NORMAL)
        self.btn_stop.config(state=tk.DISABLED)
        self._say("=" * 72)
        ok = (rc == 0)
        self._say(f"结束：退出码 {rc}，耗时 {dur:.1f} 秒，共 {self.line_count} 行日志",
                  "ok" if ok else "err")
        self._say("=" * 72)
        self.status_var.set(f"{'完成' if ok else '异常结束'} · 退出码 {rc} · 耗时 {dur:.1f}s")

        if not ok and self.line_count == 0:
            self._say("注意：程序没有任何输出就退出了。这通常是运行库缺失导致的。", "err")
            self._say("解决办法：安装 Microsoft Visual C++ 2015-2022 Redistributable (x64)，", "err")
            self._say("          并确认 LibGREATrd.dll、LibGnutrd.dll 与 exe 在同一目录。", "err")
            messagebox.showwarning(
                "程序启动失败（无任何输出）",
                "GREAT_PVT.exe 没有任何输出就退出了，通常是缺少 Visual C++ 运行库。\n\n"
                "请到微软官网下载安装：\n"
                "Visual C++ 2015-2022 Redistributable (x64)  →  vc_redist.x64.exe\n\n"
                "同时确认 LibGREATrd.dll、LibGnutrd.dll 与 exe 在同一目录下。")
        elif not ok:
            messagebox.showwarning("解算异常", f"退出码 {rc}，请查看日志中的报错信息。")

        # 解算成功且勾了自动出图 → 接着跑 Python 出图，省得再点一次。
        # 注意：出图任务自己结束时也会走到 _finish，若不区分会变成
        # "出图 → 完成 → 又出图"死循环（每 7 秒左右重复刷屏一轮）。
        # 所以用 _in_plot_task 标记"本次完成的是出图类任务"，不再连锁。
        plot_task = getattr(self, "_in_plot_task", False)
        self._in_plot_task = False
        if ok and not plot_task and self.auto_plot.get():
            self._say("已勾选『解算完成后自动出图』，3 秒后开始出图…", "info")
            self._in_plot_task = True
            self.root.after(3000, self.run_py)

        # 出图任务结束：把这次生成的图在『结果预览』页显示出来
        if self._preview_pending:
            # 全量按“最新优先”重刷：本次新图排最前面，历史图也不漏（内部会去重）
            self._preview_scan_dir()
            if self._preview_paths:
                try:
                    self.nb.select(self.preview_tab)
                except Exception:
                    pass
                self._say(f"已在『结果预览』页显示 {len(self._preview_paths)} 张图。", "ok")
            else:
                self._say("本次没有生成图片（可能没勾选任何图，或出图失败）。", "info")
            self._preview_pending = False

        # RTKLIB：rnx2rtkp 成功跑完，用 .pos 去出 ENU 图，并接进『结果预览』
        if ok and getattr(self, "_rtk_plot_target", None):
            target = self._rtk_plot_target
            self._rtk_plot_target = None
            if os.path.isfile(target):
                self._say("RTKLIB 解算完成，正在把 .pos 绘制成 ENU 图…", "info")
                self._preview_pending = True
                self._preview_baseline = self._list_out_pngs()
                self._preview_clear()
                py = next((p for p in PY_CANDIDATES
                           if os.path.isfile(p) or p == "python"), None)
                if py and os.path.isfile(RTK_PLOT):
                    self._in_plot_task = True   # RTKLIB 出图也是出图任务，防连锁
                    # RTKLIB 没有站数据目录，用 .pos 文件名建独立文件夹
                    rtk_out = self._out_dir(
                        None, tag="RTKLIB_" + os.path.splitext(os.path.basename(target))[0])
                    self.root.after(800, lambda: self._start(
                        [py, RTK_PLOT, target, rtk_out],
                        os.path.dirname(RTK_PLOT),
                        "RTKLIB 结果出图 (rtklib_plot)"))
                else:
                    self._say("缺 rtklib_plot.py 或 Python，跳过自动出图。", "err")
                    self._preview_pending = False
            else:
                self._say(f"没找到 .pos 结果：{target}", "err")
                self._preview_pending = False

    # ---------- 解算页动作 ----------
    def _update_cmd_preview(self, *_):
        """把"当前点开始解算会执行什么"实时显示出来（跟随三项选择变化）。"""
        exe, data, cfg = self.exe_var.get(), self.data_var.get(), self.cfg_var.get()
        if not (exe and data and cfg):
            self.cmd_prev.configure(
                text="将执行：（先选好 主程序 / 数据目录 / 配置方案，这里会实时显示命令）")
            return
        cfg_rel = os.path.join("xml", cfg) if os.path.isdir(os.path.join(data, "xml")) else cfg
        self.cmd_prev.configure(
            text=f"将执行：{exe} -x {cfg_rel}    （工作目录 = {data}）")

    def run_pvt(self):
        exe, data, cfg = self.exe_var.get(), self.data_var.get(), self.cfg_var.get()
        if not (os.path.isfile(exe)):
            messagebox.showerror("缺主程序", "请先选择正确的 GREAT_PVT.exe")
            return
        if not os.path.isdir(data):
            messagebox.showerror("缺数据目录", "请先选择正确的数据目录")
            return
        if not cfg:
            messagebox.showerror("缺配置", "请先选择 xml 配置方案（可点『刷新列表』）")
            return
        # 关键：xml 用相对路径，配合 cwd=数据目录
        cfg_rel = os.path.join("xml", cfg) if os.path.isdir(os.path.join(data, "xml")) else cfg
        self._in_plot_task = False   # 这是解算，不是出图连锁
        self._start([exe, "-x", cfg_rel], data, "开始 PPP 解算")

    def _out_dir(self, data=None, tag=None):
        """每次出图单独一个文件夹，和解算数据目录同名（如 分析结果/VAIN_2025081/），
        结果、图、CSV、报告全在里面，自成一格，不同测站/不同日期不混。
        - data：数据目录（用它的名字做文件夹名）
        - tag：没有单一数据目录时用（批量对比、RTKLIB 等），自动补时间戳
        返回该目录（已确保存在），并记下来给『打开输出目录/报告』用。"""
        if data:
            name = os.path.basename(os.path.normpath(data)) or "结果"
        else:
            stamp = time.strftime("%Y%m%d_%H%M%S")
            name = f"{tag or '批量对比'}_{stamp}"
        d = os.path.join(OUT_DIR, name)
        try:
            os.makedirs(d, exist_ok=True)
            self._last_out_dir = d
        except Exception as e:
            self._say(f"建输出文件夹失败，退回总目录：{e}", "err")
            return OUT_DIR
        return d

    def run_cpp(self):
        data = self.data_var.get()
        res = os.path.join(data, "result")
        if not os.path.isfile(CPP_ANALYZER):
            messagebox.showerror("缺分析程序", f"没找到：\n{CPP_ANALYZER}")
            return
        if not os.path.isdir(res):
            messagebox.showerror("缺结果目录", f"没找到解算结果目录：\n{res}")
            return
        self._start([CPP_ANALYZER, res], os.path.dirname(CPP_ANALYZER),
                    "结果分析（C++ 版，零依赖）")

    def run_py(self):
        data = self.data_var.get()
        res = os.path.join(data, "result")
        if not os.path.isfile(PY_ANALYZER):
            messagebox.showerror("缺脚本", f"没找到：\n{PY_ANALYZER}")
            return
        if not os.path.isdir(res):
            messagebox.showerror("缺结果目录", f"没找到解算结果目录：\n{res}")
            return
        py = next((p for p in PY_CANDIDATES
                   if os.path.isfile(p) or p == "python"), None)
        if not py:
            messagebox.showerror("缺 Python", "没找到可用的 Python 解释器")
            return
        plots = ",".join(k for k, v in self.plot_sel.items() if v.get())
        if plots:
            self._say(f"本次出图选项：{plots}", "info")
        else:
            self._say("提示：出图选项里没勾任何图，将只跑分析不生成图。", "info")
        self._say("提示：Python 出图需要 matplotlib / numpy，没装的话会报错。", "info")
        out = self._out_dir(data)      # 每次单独一个文件夹：分析结果/<数据目录名>/
        self._say(f"输出目录：{out}（按勾选生成折线/散点/CSV/报告等，都在这个文件夹里）", "info")
        self._preview_pending = True
        self._preview_baseline = self._list_out_pngs()
        self._preview_clear()
        self._in_plot_task = True   # 出图任务：完成后别再连锁"自动出图"
        self._start([py, PY_ANALYZER, "--plots", plots, res, out],
                    os.path.dirname(PY_ANALYZER), "结果分析（Python：按勾选出图）")

    def run_py_batch(self):
        parent = filedialog.askdirectory(
            title="选择包含多个数据目录的父文件夹（会自动扫描里面所有站的 result）")
        if not parent:
            return
        if not os.path.isfile(PY_ANALYZER):
            messagebox.showerror("缺脚本", f"没找到：\n{PY_ANALYZER}")
            return
        py = next((p for p in PY_CANDIDATES
                   if os.path.isfile(p) or p == "python"), None)
        if not py:
            messagebox.showerror("缺 Python", "没找到可用的 Python 解释器")
            return
        plots = ",".join(k for k, v in self.plot_sel.items() if v.get())
        if plots:
            self._say(f"本次出图选项：{plots}", "info")
        else:
            self._say("提示：出图选项里没勾任何图，将只跑分析不生成图。", "info")
        self._say(f"批量扫描父目录：{parent}", "info")
        self._say("会递归找出里面所有 *_sta_DF_Fixed.flt，合并到一次分析里画对比图。", "info")
        out = self._out_dir(None, tag="批量对比")   # 多站合并不属于单个站，用时间戳建夹
        self._say(f"输出目录：{out}", "info")
        self._preview_pending = True
        self._preview_baseline = self._list_out_pngs()
        self._preview_clear()
        self._in_plot_task = True   # 出图任务：完成后别再连锁"自动出图"
        self._start([py, PY_ANALYZER, "--plots", plots, parent, out],
                    os.path.dirname(PY_ANALYZER), "批量结果分析（Python：多站合并对比）")

    def run_skyplot(self):
        """画当前数据目录的天空图（读 obs 头 + 精密 SP3 轨道）。"""
        data = self.data_var.get()
        if not os.path.isdir(data):
            messagebox.showerror("没选数据目录", "先在上面的『数据目录』选一个站点数据目录。")
            return
        obs_dir = os.path.join(data, "obs")
        gnss_dir = os.path.join(data, "gnss")
        # 找 obs 文件
        obs = None
        for ext, patterns in [("obs", ["*.25o", "*.o", "*.rnx", "*.crx", "*.rxn"])]:
            for pat in patterns:
                hits = glob.glob(os.path.join(obs_dir, pat))
                if hits:
                    obs = hits[0]
                    break
            if obs:
                break
        # 找 sp3：优先多系统（WUM/MGX），再 IGS
        sp3 = None
        for pat in ["*.SP3", "*.sp3", "*_ORB.SP3", "IGS_orb.sp3"]:
            hits = glob.glob(os.path.join(gnss_dir, pat))
            if hits:
                sp3 = hits[0]
                break
        if not obs or not sp3:
            messagebox.showerror("缺文件",
                                 f"没找到观测或轨道文件。\nobs 目录：{obs_dir}\ngnss 目录：{gnss_dir}")
            return
        py = next((p for p in PY_CANDIDATES
                   if os.path.isfile(p) or p == "python"), None)
        if not py:
            messagebox.showerror("缺 Python", "没找到可用的 Python 解释器")
            return
        station = os.path.basename(data).split("_")[0][:4]
        fmt = (self.az_img_fmt.get() or "JPG").strip().lower()
        if fmt not in ("png", "jpg", "jpeg", "svg", "pdf"):
            fmt = "png"
        self._say(f"天空图：{station}（obs={os.path.basename(obs)}, sp3={os.path.basename(sp3)}）", "info")
        out = self._out_dir(data)      # 天空图也放进该站自己的文件夹
        self._say(f"输出：{os.path.join(out, '天空图_' + station + '.' + fmt)}", "info")
        self._preview_pending = True
        self._preview_baseline = self._list_out_pngs()
        self._preview_clear()
        self._in_plot_task = True   # 出图任务：完成后别再连锁"自动出图"
        self._start([py, PY_ANALYZER, "--skyplot", obs, sp3, out, station, fmt],
                    os.path.dirname(PY_ANALYZER), "天空图（Python：卫星方位/高度角）")

    def open_analysis(self):
        # 优先打开最近一次出图的独立文件夹，没有就退回总目录
        d = getattr(self, "_last_out_dir", None)
        if d and os.path.isdir(d):
            os.startfile(d)
            return
        if os.path.isdir(OUT_DIR):
            os.startfile(OUT_DIR)
        else:
            messagebox.showinfo("还没结果", f"输出目录不存在：\n{OUT_DIR}")

    def open_report(self):
        # 先找最近一次出图文件夹里的报告，再退回总目录，最后兜底递归搜
        # （文件名形如 精度统计报告_VAIN-ZIM2.md，带站名，所以按通配找）
        cands = []
        d = getattr(self, "_last_out_dir", None)
        if d:
            cands += sorted(glob.glob(os.path.join(d, "精度统计报告*.md")),
                            key=os.path.getmtime, reverse=True)
        cands += sorted(glob.glob(os.path.join(OUT_DIR, "精度统计报告*.md")),
                        key=os.path.getmtime, reverse=True)
        if os.path.isdir(OUT_DIR):
            hits = glob.glob(os.path.join(OUT_DIR, "**", "精度统计报告*.md"),
                             recursive=True)
            cands += sorted(hits, key=os.path.getmtime, reverse=True)
        rep = next((p for p in cands if os.path.isfile(p)), None)
        if rep:
            os.startfile(rep)
        else:
            messagebox.showinfo(
                "还没报告",
                f"没找到：\n{os.path.join(OUT_DIR, '精度统计报告.md')}\n\n"
                "先点『Python 出图(折+散)』或『批量出图(多目录)』，\n"
                "精度报告会随出图自动生成。")

    def stop(self):
        if self.proc and self.running:
            try:
                self.proc.terminate()
            except Exception:
                pass
            self._say("已发送停止信号…", "err")
            self.status_var.set("正在停止…")

    def open_result(self):
        res = os.path.join(self.data_var.get(), "result")
        if os.path.isdir(res):
            os.startfile(res)
        else:
            messagebox.showinfo("还没结果", f"结果目录不存在：\n{res}")

    # ---------- 数据下载页动作 ----------
    def _set_data_busy(self, busy):
        self.data_busy = busy
        st = tk.DISABLED if busy else tk.NORMAL
        self.b_search.config(state=st)
        self.b_fetch.config(state=st)

    def _enqueue_dlog(self, text, tag=None):
        self.dq.put((tag, text) if tag else text)

    def _mirror_key(self):
        """把「下载镜像」下拉框的值解析成 'bkg' / 'whu'。"""
        try:
            return (self.mirror_src.get().split() or ["bkg"])[0]
        except Exception:
            return "bkg"

    def do_search_data(self):
        if self.data_busy:
            return
        if fetcher is None:
            self._dlog("✗ 数据获取助手模块未加载，无法检索", "err")
            return
        sta, yr, doy = self.st_var.get().strip(), self.yr_var.get().strip(), self.doy_var.get().strip()
        if not (sta and yr and doy):
            self._dlog("✗ 请填全 测站 / 年 / 年积日", "err")
            return
        self._set_data_busy(True)
        self._progress_reset("正在检索…")

        def worker():
            try:
                _t0 = time.time()
                src = self.prod_src.get().split()[0] or "cod"
                mir = self._mirror_key()
                info = fetcher.search(sta, yr, doy, src, mirror=mir)
                _dt = time.time() - _t0
                self._enqueue_dlog(f"\n=== {sta.upper()} {yr} 第 {doy} 天 | "
                                   f"GPS 周 {info['gps_week']} | 检索用时 {_dt:.1f}s ===", "info")
                self._enqueue_dlog(f"-- 数据源：{'武大国内镜像' if mir == 'whu' else 'BKG 官方'} --", "info")
                self._enqueue_dlog("-- 观测 / 导航（按归档）--")
                for arch, name, url, kind in info["obs"]:
                    self._enqueue_dlog(f"  [{arch:6}] {kind:10} {name}")
                self._enqueue_dlog(f"-- 精密产品（源：{src}）--")
                for kind, fn, url in info["products"]:
                    self._enqueue_dlog(f"  [{kind:3}] {fn}")
                if not info["obs"]:
                    self._enqueue_dlog("  （两个归档里都没找到该站这一天的文件，确认站名 / 年积日）", "err")
                if info.get("outage_warning"):
                    self._enqueue_dlog("  " + info["outage_warning"], "warn")
                if info["obs"]:
                    self._enqueue_dlog("\n检索完成，点『② 下载并整理』即可获取。", "ok")
            except Exception as e:
                self._enqueue_dlog(f"✗ 检索出错：{e}", "err")
            finally:
                self._set_data_busy(False)

        threading.Thread(target=worker, daemon=True).start()

    def do_fetch_data(self):
        if self.data_busy:
            return
        if fetcher is None:
            self._dlog("✗ 数据获取助手模块未加载，无法下载", "err")
            return
        try:
            sta = self.st_var.get().strip().upper()
            yr = int(self.yr_var.get())
            doy = int(self.doy_var.get())
        except ValueError:
            self._dlog("✗ 年份和年积日必须是整数", "err")
            return
        # 站名允许字母+数字：IGS 站名大量含数字（ZIM2、YAR2、HOB2、KAT1、DAV1…），
        # 之前用 isalpha() 会把这些站全拦下（检索能过、下载被卡）
        if not re.fullmatch(r"[A-Za-z0-9]{4}", sta):
            self._dlog("✗ 测站名应为 4 位字母或数字（如 AAER、BJFS、ZIM2）", "err")
            return
        # 连续下载多天：把 DOY ~ DOY2 之间每一天都拉下来
        doy_end = doy
        if self.multi_day.get():
            try:
                doy_end = int(self.doy2_var.get())
            except ValueError:
                self._dlog("✗ 结束年积日必须是整数", "err")
                return
            if doy_end < doy:
                self._dlog("✗ 结束年积日不能小于开始年积日", "err")
                return
        days = list(range(doy, doy_end + 1))
        parent = self.out_var.get().strip() or os.path.join(BASE, "sample_data")
        self._set_data_busy(True)
        self.multi_stop = False
        self._dl_total = 0
        self._dl_done = 0
        self._progress_reset("准备下载…" if len(days) <= 1 else f"共 {len(days)} 天")
        if len(days) > 1:
            self.b_abort.config(state=tk.NORMAL)
            self._dlog(f"== 连续下载 {sta} {yr} 年第 {days[0]}~{days[-1]} 天，"
                       f"共 {len(days)} 天 ==", "info")

        def worker():
            ok_days, last = 0, None
            try:
                for i, d in enumerate(days, 1):
                    if self.multi_stop:
                        self._dlog("已手动中断。", "warn")
                        break
                    target = os.path.join(parent, f"{sta}_{yr}{d:03d}")
                    if len(days) > 1:
                        # 按天推进度条（这是"连续多天"最直观的进度）
                        self.root.after(0, lambda i=i: self._progress(
                            (i - 1) * 100.0 / len(days), f"第 {i}/{len(days)} 天"))
                        self._enqueue_dlog(f"\n--- [{i}/{len(days)}] {sta} {yr} 第 {d:03d} 天 ---", "info")
                    src = self.prod_src.get().split()[0] or "cod"
                    mir = self._mirror_key()
                    try:
                        res = fetcher.fetch(sta, yr, d, target,
                                            log=self._enqueue_dlog, source=src,
                                            mirror=mir)
                    except Exception as e:
                        self._enqueue_dlog(f"✗ 第 {d:03d} 天下载出错：{e}", "err")
                        continue
                    if res:
                        ok_days += 1
                        last = res
                        self._enqueue_dlog(f"✔ 第 {d:03d} 天完成：{res}", "ok")
                    elif any(os.path.isfile(os.path.join(target, "xml", n))
                             for n in (f"GREAT_PPP_{sta}_GPS_IGS.xml",
                                       f"GREAT_PPP_{sta}_MULTI_COD.xml")):
                        # 下载中途出错，但目录里已有上次下好的完整数据 → 照样可用
                        ok_days += 1
                        last = target
                        self._enqueue_dlog(f"⚠ 第 {d:03d} 天本次下载未完成，"
                                           f"但目录里已有完整数据，可直接解算：{target}", "warn")
                    else:
                        self._enqueue_dlog(f"✗ 第 {d:03d} 天获取失败，见上方日志。", "err")
                if last:
                    self.last_fetched = last
                    self.root.after(0, lambda: self.b_use.config(state=tk.NORMAL))
                    # 顺手把『后处理定位』页的 观测/星历/输出 也填好，用户切过去直接就能解算。
                    # 这里在子线程里，tk 变量只能在主线程改，所以排队到 after 里做。
                    self.root.after(0, lambda p=last: self._rtk_fill_from_day(p, quiet=True))
                    self._enqueue_dlog(
                        f"\n✔ 完成 {ok_days}/{len(days)} 天，最后一个目录：{last}", "ok")
                    self._enqueue_dlog(
                        "点『用这份数据解算』即可自动切到解算页并选好目录；"
                        "『RTKLIB 工具 → 后处理定位』页的观测/星历也已自动填好。", "ok")
                else:
                    self._enqueue_dlog("\n✗ 获取失败，见上方日志。", "err")
            finally:
                self._set_data_busy(False)
                self.b_abort.config(state=tk.DISABLED)
                self.root.after(0, lambda: self._progress_done(
                    f"{ok_days}/{len(days)} 天"))

        threading.Thread(target=worker, daemon=True).start()

    def abort_multi(self):
        """中断正在进行的连续多天下载"""
        self.multi_stop = True
        self.b_abort.config(state=tk.DISABLED)
        self._dlog("正在中断…（当前这一天跑完就停）", "warn")

    def use_fetched(self):
        """把下载好的目录回填到解算页，并跳过去。"""
        if self.last_fetched and os.path.isdir(self.last_fetched):
            self.data_var.set(self.last_fetched)
            self.refresh_cfg()
            self.nb.select(0)
            self._say(f"已切换到数据目录：\n  {self.last_fetched}", "info")
            self._say("确认主程序 + 配置方案后，点『开始解算』。", "info")
            # 顺手把『RTKLIB 工具 → 后处理定位』页的文件也填好，省得切过去还要点浏览
            if self._rtk_fill_from_day(self.last_fetched, quiet=True):
                self._say("『RTKLIB 工具 → 后处理定位』页的文件也已按这份数据填好了。", "info")
        else:
            messagebox.showinfo("还没数据", "请先点『② 下载并整理』，成功后再用这份数据解算。")


def main():
    # 让 tkinter 在高分屏上清晰（失败也无所谓）
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    # 把启动期未处理异常落盘到 启动日志.txt（与 bat 共享），方便排查"GUI 不显示"
    _LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "启动日志.txt")
    try:
        main()
    except Exception:
        import time, traceback
        with open(_LOG, "a", encoding="utf-8") as _f:
            _f.write(f"\n[{time.strftime('%H:%M:%S')}] 启动器 GUI 异常：\n")
            traceback.print_exc(file=_f)
        raise
