# -*- coding: utf-8 -*-
r"""
Anubis 数据质量工具箱 —— 独立 GUI 启动器
================================================================
给 G-Nut/Anubis 命令行程序包一个能点能看的窗口。界面视觉与大工具箱
（GREAT-PVT 启动器）保持同一套规范：

  · 渐变蓝标题横幅 + 底部状态栏（彩点 / 状态文字 / 进度条）
  · 圆角卡片 + 双层柔和阴影；卡片标题 10pt 粗体
  · 主按钮实心蓝大按钮，次要操作白底描边，工具操作幽灵按钮
  · 自绘勾选框（蓝底白 ✓）；标签页选中 = 白底主色字
  · 全窗口统一 SP 间距与字重（标题 15 > 卡片标题 10 > 正文 9pt）

两个页签：
  页签①「数据下载」：从 BKG 镜像检索并下载 IGS 观测/广播星历
                   （内置 685 站清单，自动 Hatanaka 解压；
                    没有本地数据才用，有数据直接跳过）
  页签②「质量检测」：选观测文件（建议配广播星历），测站/时间自动
                   从 RINEX 头读 → 一键运行 → 出完整率/多路径/
                   高度角/天空图/起落弧段/信噪比，格式可选
                   PNG / JPG / SVG / PDF

两页共用底部的运行日志和结果预览。

运行：双击同目录"启动Anubis质量检测.bat"，或 python Anubis质量检测GUI.py
"""

import os
import re
import sys
import time
import queue
import threading
import subprocess
import traceback
import datetime as dt
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk, filedialog, messagebox, scrolledtext

try:
    from PIL import Image, ImageTk
    _HAVE_PIL = True
except Exception:
    Image = ImageTk = None
    _HAVE_PIL = False


def get_base_dir():
    """软件根目录。打包成 exe 后从 exe 所在目录往上找含 bin\\Anubis 或 sample_data 的层。"""
    if getattr(sys, "frozen", False):
        d = os.path.dirname(os.path.abspath(sys.executable))
        for _ in range(6):
            if os.path.isdir(os.path.join(d, "sample_data")) or \
               os.path.isfile(os.path.join(d, "bin", "Anubis", "Anubis.exe")):
                return d
            nd = os.path.dirname(d)
            if nd == d:
                break
            d = nd
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


BASE = get_base_dir()
ANUBIS_QC = os.path.join(BASE, "源码", "Python分析代码", "anubis_qc.py")
QC_SUMMARY = os.path.join(BASE, "源码", "Python分析代码", "qc_summary.py")
BATCH_QC = os.path.join(BASE, "源码", "Python分析代码", "batch_qc.py")
OUT_ROOT = os.path.join(BASE, "分析结果")
EXE_CANDIDATES = [
    os.path.join(BASE, "bin", "Anubis", "Anubis.exe"),
    os.path.join(BASE, "bin", "Anubis.exe"),
    os.path.join(BASE, "Anubis.exe"),
]

# 候选 Python 解释器（仅命令行兜底用；正常都走同进程 import）
PY_CANDIDATES = [
    os.path.join(os.path.expanduser("~"), "AppData", "Local", "Programs",
                 "Python", "Python313", "python.exe"),
    "python",
]

# 数据下载（BKG 镜像检索/下载/Hatanaka 解压，与大工具箱「数据获取助手」同源）
DATA_FETCH = os.path.join(BASE, "源码", "Python分析代码", "data_fetch.py")
DL_ROOT = os.path.join(BASE, "数据下载")
KIND_LABEL = {
    "obs3": "RINEX3 观测",
    "obs2": "RINEX2 观测",
    "nav_mixed": "混合导航（多系统星历）",
    "nav_gps": "GPS 广播导航",
}

# 结果预览缩略图盒子尺寸（图片在盒内等比缩放，保证网格整齐）
PREVIEW_TW, PREVIEW_TH = 300, 200

# ---------------------------------------------------------------------------
# 视觉风格：与大工具箱（GREAT-PVT 启动器）同一套浅色现代风。配色改一处全窗生效。
# ---------------------------------------------------------------------------
COLORS = {
    "bg":        "#F4F6F9",   # 窗口底色
    "card":      "#FFFFFF",   # 卡片 / 输入区
    "border":    "#E3E8EF",   # 描边
    "shadow1":   "#E7ECF3",   # 阴影外层（深一档）
    "shadow2":   "#EFF2F7",   # 阴影内层（浅一档）
    "primary":   "#2563EB",   # 主色（蓝）
    "primary_d": "#1E40AF",   # 主色深（悬停）
    "primary_l": "#EFF6FF",   # 主色浅底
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

# 间距规范：全窗口只用这几档，保证排版节奏一致
SP = {"xs": 4, "s": 8, "m": 12, "l": 16, "xl": 24}


def mix(c1, c2, t):
    """两个 #RRGGBB 颜色线性插值（用于标题栏渐变）"""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02X%02X%02X" % tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def rr(cv, x1, y1, x2, y2, r, **kw):
    """圆角矩形（tkinter 没有原生的，用平滑多边形画）"""
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    kw.setdefault("tags", "deco")
    return cv.create_polygon(pts, smooth=True, **kw)


class Card(tk.Frame):
    """圆角卡片 + 双层柔和阴影。用法：card.inner 里正常 pack/grid。

    圆角背景用一张 place 铺满的装饰画布画（不参与布局），内容层 inner 是
    普通 Frame，卡片能像普通控件一样被拉伸，窗口变小也不会把内容挤没。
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
        # 柔和阴影：两层圆角矩形错位叠加，干净不脏
        rr(cv, 8, 6, w - 4, h - 1, 14, fill=COLORS["shadow1"], outline="")
        rr(cv, 6, 4, w - 6, h - 2, 14, fill=COLORS["shadow2"], outline="")
        rr(cv, 5, 2, w - 7, h - 5, 14, fill=COLORS["card"], outline=COLORS["border"])


class CCheck(tk.Canvas):
    """扁平风勾选框。

    为什么不用 ttk.Checkbutton：程序用的 clam 主题，选中时画的是"叉"，
    视觉上像"出错"，这里自绘成蓝底白色 ✓，符合"勾选=勾号"的直觉。
    用法：CCheck(parent, text="标签", variable=BooleanVar)
    """

    BOX = 15    # 方框边长
    ROW = 22    # 行高

    def __init__(self, master, text, variable, command=None):
        super().__init__(master, bg=COLORS["card"], highlightthickness=0,
                         bd=0, cursor="hand2")
        self._text, self._var, self._cmd = text, variable, command
        self._hover = False
        # 宽度只在构造时算一次并固定住，重画不改尺寸，布局不会移动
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


class RButton(tk.Canvas):
    """圆角按钮，带悬停/按下/禁用三态。

    kind：primary 实心蓝（主操作）| secondary 白底描边（次操作）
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

    def __init__(self, master, text, command=None, kind="secondary",
                 state=tk.NORMAL):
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
        root.title("Anubis 数据质量工具箱 —— GNSS 观测数据质量检测与可视化")
        root.geometry("1020x720")
        root.minsize(900, 620)
        root.configure(bg=COLORS["bg"])

        self.q = queue.Queue()
        self.proc = None
        self.running = False
        self.dl_running = False
        self.dl_results = []
        self._imgs = []          # 防缩略图被 GC
        self._preview_paths = []
        # 日志全屏窗口状态
        self._zoom_font = 10
        self._log_zoom_win = None
        self._log_zoom_txt = None
        self._log_zoom_auto = None
        self._zoom_fs = True

        # 批量处理页变量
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

        # 批量下载变量（和批量处理同一个页签，下完直接开跑）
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

        self._setup_style()
        self._diag_err = None
        try:
            self._build_ui()
        except Exception:
            self._diag_err = traceback.format_exc()
            raise
        if os.environ.get("ANUBIS_UI_DIAG"):
            self._install_diag()

        self._say("就绪。两步走：① 数据下载（有本地数据可跳过）→ ② 质量检测。", "ok")
        root.after(120, self._pump)

    def _install_diag(self):
        """诊断钩子（仅当环境变量 ANUBIS_UI_DIAG=1 时启用）：
        捕获 Tk 回调静默异常 + 3 秒后转储全部布局几何信息到固定文件。"""
        path = os.environ.get("ANUBIS_DIAG_FILE", os.path.join(os.environ.get("TEMP", "."), "_app_diag.txt"))
        root = self.root

        def _cb_exc(exc_type, exc, tb):
            try:
                with open(path, "a", encoding="utf-8") as f:
                    f.write("\n[CALLBACK EXC @%s] %s: %s\n%s" % (
                        time.strftime("%H:%M:%S"), exc_type.__name__, exc,
                        "".join(traceback.format_tb(tb))))
            except Exception:
                pass
        root.report_callback_exception = _cb_exc

        def dump():
            try:
                buf = []
                buf.append("frozen=%s exe=%s" % (
                    getattr(sys, "frozen", False),
                    sys.executable if getattr(sys, "frozen", False) else "-"))
                buf.append("diag_err=%s" % (self._diag_err,))
                try:
                    buf.append("patchlevel=%s theme=%s scaling=%s" % (
                        root.tk.eval("info patchlevel"),
                        root.tk.call("ttk::style", "theme", "use"),
                        root.tk.call("tk", "scaling")))
                except Exception as e:
                    buf.append("style info err: %s" % e)
                buf.append("root=%dx%d mapped=%s" % (
                    root.winfo_width(), root.winfo_height(), root.winfo_ismapped()))
                for ch in root.winfo_children():
                    buf.append("  child %-14s mapped=%s %dx%d %s" % (
                        ch.winfo_class(), ch.winfo_ismapped(),
                        ch.winfo_width(), ch.winfo_height(), ch))
                p = getattr(self, "paned", None)
                if p is not None:
                    buf.append("paned mapped=%s %dx%d panes=%s sashpos=%s" % (
                        p.winfo_ismapped(), p.winfo_width(), p.winfo_height(),
                        list(p.panes()),
                        [p.sashpos(i) for i in range(len(p.panes()) - 1)]
                        if len(p.panes()) > 1 else "-"))
                    for pane in p.panes():
                        w = root.nametowidget(pane)
                        buf.append("  pane %-12s mapped=%s %dx%d parent=%s" % (
                            w.winfo_class(), w.winfo_ismapped(),
                            w.winfo_width(), w.winfo_height(), w.winfo_parent()))
                nb = self.nb
                buf.append("nb mapped=%s %dx%d tabs=%d select=%s" % (
                    nb.winfo_ismapped(), nb.winfo_width(), nb.winfo_height(),
                    len(nb.tabs()), nb.select()))
                for t in nb.tabs():
                    w = root.nametowidget(t)
                    buf.append("  tab mapped=%s %dx%d %s" % (
                        w.winfo_ismapped(), w.winfo_width(), w.winfo_height(), t))
                cur = root.nametowidget(nb.select())
                for ch in cur.winfo_children():
                    buf.append("  page-child %-12s mapped=%s %dx%d" % (
                        ch.winfo_class(), ch.winfo_ismapped(),
                        ch.winfo_width(), ch.winfo_height()))
                with open(path, "w", encoding="utf-8") as f:
                    f.write("\n".join(buf))
            except Exception:
                try:
                    with open(path, "a", encoding="utf-8") as f:
                        f.write("\n[DUMP EXC]\n" + traceback.format_exc())
                except Exception:
                    pass
        root.after(3000, dump)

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

        # 下载列表：行高一点、表头加粗，选中用主色浅底
        st.configure("Treeview", font=(FONT, 9), rowheight=26,
                     background=c["card"], fieldbackground=c["card"],
                     borderwidth=0)
        st.configure("Treeview.Heading", font=(FONT, 9, "bold"),
                     background="#EDF1F7", foreground=c["text"], padding=(6, 4))
        st.map("Treeview",
               background=[("selected", c["primary_l"])],
               foreground=[("selected", c["primary_d"])])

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
        self.head.create_text(20, 22, anchor="w", text="Anubis 数据质量工具箱",
                              font=(FONT, 15, "bold"), fill="#FFFFFF")
        self.head.create_text(20, 44, anchor="w",
                              text="GNSS 观测数据质量检测与可视化 ｜ G-Nut/Anubis 2.x",
                              font=(FONT, 9), fill="#BFDBFE")
        self.head_hint = self.head.create_text(0, 32, anchor="e", text="",
                                               font=(FONT, 9), fill="#BFDBFE")

        # ---- 底部状态栏（必须先于中间内容打包，否则被 expand 挤成 0 高）----
        bar = tk.Frame(self.root, bg=c["card"], height=32)
        bar.pack(fill=tk.X, side=tk.BOTTOM)
        bar.pack_propagate(False)
        tk.Frame(bar, bg=c["border"], height=1).pack(fill=tk.X, side=tk.TOP)
        self.dot = tk.Canvas(bar, width=10, height=10, bg=c["card"],
                             highlightthickness=0)
        self.dot.pack(side=tk.LEFT, padx=(SP["l"], 6), pady=4)
        self.dot_circle = rr(self.dot, 1, 1, 9, 9, 4, fill="#9CA3AF", outline="")
        self.status = tk.StringVar(value="就绪")
        ttk.Label(bar, textvariable=self.status, background=c["card"],
                  foreground=c["text"], font=(FONT, 9),
                  padding=(0, 6)).pack(side=tk.LEFT)
        self.pbar = ttk.Progressbar(bar, mode="indeterminate", length=60)
        self.pbar.pack(side=tk.RIGHT, padx=(0, SP["s"]))
        self.bar_right = tk.Label(bar, text=OUT_ROOT, bg=c["card"], fg=c["muted"],
                                  font=(FONT, 8))
        self.bar_right.pack(side=tk.RIGHT, padx=SP["l"])

        # ---- 主体标签页 ----
        self.nb = ttk.Notebook(self.root)
        self.page_dl = tk.Frame(self.nb, bg=COLORS["bg"])
        self.page_qc = tk.Frame(self.nb, bg=COLORS["bg"])
        self.page_pv = tk.Frame(self.nb, bg=COLORS["bg"])
        self.nb.add(self.page_dl, text="  ① 数据下载  ")
        self.nb.add(self.page_qc, text="  ② 质量检测  ")
        self.nb.add(self.page_pv, text="  ③ 结果预览  ")

        # 站名清单（用于下载页下拉自动补全，对齐大工具箱）
        self.dl_stations = []
        try:
            m = self._load_fetch()
            if m is not None:
                self.dl_stations, _ = m.load_stations_list()
        except Exception:
            pass

        # 页签①：数据下载 / 页签②：质量检测 / 页签③：结果预览
        self._build_download_card()
        self._build_qc_cards()
        self._build_preview_tab()

        # 页签④：批量处理（文件夹 → 并行跑 → 对比报告）
        self.page_batch = tk.Frame(self.nb, bg=COLORS["bg"])
        self.nb.add(self.page_batch, text="  ④ 批量处理  ")
        self._build_batch_tab()

        # ---- 运行日志（两页共用，浅色风格 + 工具条，对齐大工具箱）----
        clog = Card(self.root, "运行日志 —— 下载和质量检测的过程都显示在这里")
        lbar = tk.Frame(clog.inner, bg=COLORS["card"])
        lbar.pack(fill=tk.X, padx=SP["l"], pady=(SP["s"], 0))
        RButton(lbar, "⛶  全屏放大", self._open_log_zoom, kind="ghost"
                ).pack(side=tk.LEFT)
        RButton(lbar, "清空", lambda: self.log_txt.delete("1.0", tk.END),
                kind="ghost").pack(side=tk.LEFT, padx=(SP["s"], 0))
        RButton(lbar, "导出 txt", self.export_log, kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        self.log_txt = scrolledtext.ScrolledText(
            clog.inner, font=(FONT, 9), undo=False, wrap=tk.WORD,
            bg=COLORS["card"], fg=COLORS["text"], insertbackground=COLORS["text"],
            relief="flat", borderwidth=0, highlightthickness=1,
            highlightbackground=COLORS["border"], highlightcolor=COLORS["primary"])
        self.log_txt.pack(fill=tk.BOTH, expand=True, padx=SP["l"],
                          pady=(0, SP["m"] + 4))
        self.log_txt.tag_config("err", foreground=COLORS["err"])
        self.log_txt.tag_config("ok", foreground=COLORS["ok"])
        self.log_txt.tag_config("info", foreground=COLORS["primary"])
        self.log_txt.tag_config("warn", foreground=COLORS["warn"])
        self.log_txt.config(state=tk.DISABLED)

        # ---- 上下布局：上面标签页（含结果预览），下面运行日志（两页共用）----
        # 注意：这里不用 ttk.PanedWindow —— 冻结 exe 里 PanedWindow 的 pane
        # 在部分机器上不渲染（布局正常但整块空白），普通 pack 稳定且与大箱一致。
        clog.configure(height=190)
        clog.pack_propagate(False)
        clog.pack(side=tk.BOTTOM, fill=tk.X, padx=SP["l"], pady=(0, SP["s"]))
        self.nb.pack(fill=tk.BOTH, expand=True)

        # 标题栏右侧提示：BKG 站名数（拿不到就显示静态说明）
        hint = "G-Nut/Anubis 2.x ｜ BKG 镜像下载 ｜ 7 类质量图"
        try:
            mod = self._load_fetch()
            if mod is not None:
                stations, _ = mod.load_stations_list()
                if stations:
                    hint = "BKG 站名 {} 个 ｜ 内置示例 ACRE".format(len(stations))
        except Exception:
            pass
        self.head.itemconfigure(self.head_hint, text=hint)

    def _paint_header(self, event=None):
        cv = self.head
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 10 or h < 10:
            return
        cv.delete("grad")
        for i in range(h):
            cv.create_line(0, i, w, i, fill=mix("#2563EB", "#1E40AF",
                                                i / max(h - 1, 1)),
                           tags="grad")
        cv.tag_lower("grad")
        cv.coords(self.head_hint, w - 20, 32)

    # ---------- 状态栏小工具 ----------
    def _dot(self, color):
        try:
            self.dot.itemconfig(self.dot_circle, fill=color)
        except Exception:
            pass

    def _busy(self, on):
        """运行中：彩点变主色 + 不确定进度条跑起来。"""
        try:
            if on:
                self._dot(COLORS["primary"])
                self.pbar.start(12)
            else:
                self.pbar.stop()
        except Exception:
            pass

    # ---------- 页签切换 ----------
    def _goto_dl(self):
        self.nb.select(self.page_dl)

    def _goto_qc(self):
        self.nb.select(self.page_qc)

    # ---------- 页签①：数据下载 ----------
    def _build_download_card(self):
        cd = Card(self.page_dl, "数据下载")
        cd.pack(fill=tk.X, padx=SP["l"], pady=(SP["m"], 0))
        tk.Label(cd.inner, text="BKG 公共镜像检索 / 下载 / 自动 Hatanaka 解压；"
                                "已有本地数据可跳过，直接去 ② 质量检测。",
                 bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 8)).pack(anchor="w", padx=SP["l"], pady=(0, 2))

        self.dl_site = tk.StringVar()
        self.dl_year = tk.StringVar(value=str(dt.date.today().year))
        self.dl_doy = tk.StringVar()
        self.dl_fill = tk.BooleanVar(value=True)
        self.dl_status = tk.StringVar(value="填测站 4 字码 + 年 + 年积日，点『检索可用文件』")
        # 单站下载的镜像：BKG 官方 vs 武大国内镜像（导航批量下载限流时用后者）
        self.dl_mirror = tk.StringVar(value="bkg  BKG 官方（默认，导航有限流）")

        r1 = tk.Frame(cd.inner, bg=COLORS["card"])
        r1.pack(fill=tk.X, padx=SP["l"], pady=(SP["xs"], 0))
        tk.Label(r1, text="测站", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        self.dl_cb = ttk.Combobox(r1, textvariable=self.dl_site, width=8,
                                  values=self.dl_stations)
        self.dl_cb.pack(side=tk.LEFT, padx=(SP["s"], 0))
        self.dl_date_hint = tk.Label(r1, text="", bg=COLORS["card"],
                                     fg=COLORS["primary"], font=(FONT, 9))
        self.dl_date_hint.pack(side=tk.LEFT, padx=(SP["s"], 0))
        self.dl_year.trace_add("write", self._update_dl_date_hint)
        self.dl_doy.trace_add("write", self._update_dl_date_hint)
        self._update_dl_date_hint()
        tk.Label(r1, text="年", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["m"], 2))
        ttk.Entry(r1, textvariable=self.dl_year, width=5).pack(side=tk.LEFT)
        tk.Label(r1, text="年积日", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["m"], 2))
        ttk.Entry(r1, textvariable=self.dl_doy, width=4).pack(side=tk.LEFT)
        tk.Label(r1, text="下载镜像", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["m"], 2))
        ttk.Combobox(r1, textvariable=self.dl_mirror, width=28, state="readonly",
                     values=["bkg  BKG 官方（默认，导航有限流）",
                             "whu  武大国内镜像（不限流）"]
                     ).pack(side=tk.LEFT)
        self.btn_dl_search = RButton(r1, "检索可用文件", self._dl_search,
                                     kind="primary")
        self.btn_dl_search.pack(side=tk.LEFT, padx=SP["m"])
        RButton(r1, "打开下载目录", self._dl_open_dir).pack(side=tk.LEFT)

        r1b = tk.Frame(cd.inner, bg=COLORS["card"])
        r1b.pack(fill=tk.X, padx=SP["l"], pady=(SP["xs"], 0))
        tk.Label(r1b, textvariable=self.dl_status, bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 8)).pack(side=tk.LEFT)
        RButton(r1b, "填好了，去检测 →", self._goto_qc,
                kind="success").pack(side=tk.RIGHT)

        r2 = tk.Frame(cd.inner, bg=COLORS["card"])
        r2.pack(fill=tk.X, padx=SP["l"], pady=(SP["s"], 0))
        self.dl_tree = ttk.Treeview(
            r2, columns=("kind", "name", "arc", "kindcode", "url"),
            displaycolumns=("kind", "name", "arc"),
            show="headings", height=7, selectmode="extended")
        self.dl_tree.heading("kind", text="类型")
        self.dl_tree.column("kind", width=150, anchor="w")
        self.dl_tree.heading("name", text="文件名（BKG 原始名）")
        self.dl_tree.column("name", width=330, anchor="w")
        self.dl_tree.heading("arc", text="归档")
        self.dl_tree.column("arc", width=70, anchor="w")
        vsb = ttk.Scrollbar(r2, orient="vertical", command=self.dl_tree.yview)
        self.dl_tree.configure(yscrollcommand=vsb.set)
        self.dl_tree.pack(side=tk.LEFT, fill=tk.X, expand=True)
        vsb.pack(side=tk.LEFT, fill=tk.Y)

        r3 = tk.Frame(cd.inner, bg=COLORS["card"])
        r3.pack(fill=tk.X, padx=SP["l"], pady=(SP["s"], SP["m"]))
        self.btn_dl_go = RButton(r3, "下载选中文件", self._dl_download,
                                 kind="primary")
        self.btn_dl_go.pack(side=tk.LEFT)
        CCheck(r3, "下载后自动跳到检测页并填入",
               self.dl_fill).pack(side=tk.LEFT, padx=(SP["m"], 0))
        tk.Label(r3, text="默认全选；观测 + 导航都下，才能出天空图/多路径图。",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).pack(side=tk.LEFT, padx=SP["m"])

    def _load_fetch(self):
        try:
            if not os.path.isfile(DATA_FETCH):
                return None
            import importlib.util
            spec = importlib.util.spec_from_file_location("data_fetch", DATA_FETCH)
            mod = importlib.util.module_from_spec(spec)
            sys.modules["data_fetch"] = mod
            spec.loader.exec_module(mod)
            return mod
        except Exception:
            return None

    def _dl_search(self):
        if self.dl_running:
            messagebox.showinfo("忙", "正在下载，请先等当前任务结束。")
            return
        st = self.dl_site.get().strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{4}", st):
            messagebox.showerror("测站码不对",
                                 "测站码是 4 位字母/数字（如 AAER、BJFS、ACRE）。")
            return
        try:
            y = int(self.dl_year.get().strip())
            d = int(self.dl_doy.get().strip())
        except ValueError:
            messagebox.showerror("日期不对",
                                 "年填 4 位（如 2025），年积日填 1~366（如 81）。")
            return
        if not (2020 <= y <= 2035 and 1 <= d <= 366):
            messagebox.showerror("日期不对", "年要在 2020~2035 之间，年积日 1~366。")
            return
        mirror = (self.dl_mirror.get().split() or ["bkg"])[0]
        self.dl_running = True
        self.btn_dl_search.config(state=tk.DISABLED)
        self.dl_status.set("正在检索 {} {}-{:03d} …".format(st, y, d))
        self.dl_tree.delete(*self.dl_tree.get_children())
        self._busy(True)
        self.status.set("正在检索 {} {}-{:03d} …".format(st, y, d))
        self._say("=" * 66)
        self._say("[{}] 检索 {} 站 {} 年第 {:03d} 天（{}）…".format(
            time.strftime("%H:%M:%S"), st, y, d,
            "武大国内镜像" if mirror == "whu" else "BKG 镜像"))

        def worker():
            hits, err = [], None
            try:
                mod = self._load_fetch()
                if mod is None:
                    raise RuntimeError("找不到 data_fetch.py，期望在：\n" + DATA_FETCH)
                hits = mod.search_obs(st, y, d, mirror=mirror)
            except Exception as e:
                err = e
            self.q.put(("__DL_SEARCH__", st, y, d, hits, err))

        threading.Thread(target=worker, daemon=True).start()

    def _dl_search_done(self, st, y, d, hits, err):
        self.dl_running = False
        self.btn_dl_search.config(state=tk.NORMAL)
        self._busy(False)
        if err is not None:
            self.dl_status.set("检索失败：{}".format(err))
            self.status.set("检索失败")
            self._dot(COLORS["err"])
            self._say("✗ 检索失败：{}".format(err), "err")
            return
        if not hits:
            warn = ""
            try:
                mod = self._load_fetch()
                if mod is not None:
                    warn = mod.get_outage_warning(st, y, d) or ""
            except Exception:
                pass
            self.dl_status.set("没有检索到文件（站点/日期可能不存在）")
            self.status.set("没有检索到文件")
            self._dot(COLORS["warn"])
            self._say("（没有可用文件）{}".format(warn), "err" if not warn else None)
            return
        self.dl_results = hits
        for a, name, url, kind in hits:
            self.dl_tree.insert("", tk.END, values=(
                KIND_LABEL.get(kind, kind), name, a, kind, url))
        for i in self.dl_tree.get_children():
            self.dl_tree.selection_add(i)
        self.dl_status.set("检索到 {} 个文件（默认全选，可 Ctrl 点掉不要的）".format(len(hits)))
        self.status.set("检索到 {} 个文件".format(len(hits)))
        self._dot(COLORS["ok"])
        self._say("✔ 检索到 {} 个文件，点『下载选中文件』。".format(len(hits)), "ok")

    def _dl_download(self):
        if self.dl_running:
            messagebox.showinfo("忙", "有任务正在运行，请先等它结束。")
            return
        sel = self.dl_tree.selection()
        if not sel:
            messagebox.showwarning("没选文件", "请先在列表里选中要下载的文件。")
            return
        mod = self._load_fetch()
        if mod is None:
            messagebox.showerror("缺模块",
                                 "找不到 data_fetch.py，期望在：\n" + DATA_FETCH)
            return
        st = self.dl_site.get().strip().upper()
        y = int(self.dl_year.get().strip())
        d = int(self.dl_doy.get().strip())
        items = []
        for i in sel:
            v = self.dl_tree.item(i, "values")
            # 列布局：(类型标签, 文件名, 大小, kind, url) → 取 kind/文件名/url
            items.append((str(v[3]), str(v[1]), str(v[4])))
        outdir = os.path.join(DL_ROOT, "{}_{}{:03d}".format(st, y, d))

        self.dl_running = True
        self.btn_dl_go.config(state=tk.DISABLED)
        self.btn_dl_search.config(state=tk.DISABLED)
        self.dl_status.set("下载中…（{} 个文件）".format(len(items)))
        self.status.set("下载中…（{} 个文件）".format(len(items)))
        self._busy(True)
        self._say("=" * 66)
        self._say("[{}] 开始下载 {} 个文件到：{}".format(
            time.strftime("%H:%M:%S"), len(items), outdir))

        def worker():
            files, errs, pairs = [], [], []
            try:
                os.makedirs(outdir, exist_ok=True)
                for n, (kind, fn, url) in enumerate(items, 1):
                    dest = os.path.join(outdir, fn)
                    self.q.put("[{}/{}] 下载 {} …".format(n, len(items), fn))
                    p = mod.download_file(
                        url, dest, log=lambda s: self.q.put(str(s)))
                    if p is None:
                        errs.append(fn)
                        continue
                    low = p.lower()
                    try:
                        # Unix compress（老日期的 .Z，gzip 的算法解不了）
                        if low.endswith(".z"):
                            self.q.put("  检测到 Unix compress(.Z)，解压中…")
                            p = mod.gunzip_if_needed(p)
                            low = p.lower()
                        if low.endswith(".gz") and ".crx.gz" not in low:
                            p = mod.gunzip_if_needed(p)
                            # RINEX2 Hatanaka：.25d.gz/.26d.gz gunzip 后仍是压缩态，
                            # 需要再解一层才变成 .NNo（直接给 Anubis 会读不了）
                            if re.search(r"\.\d{2}d$", p.lower()):
                                self.q.put("  检测到 RINEX2 Hatanaka 压缩，再解一层…")
                                p = mod._hatanaka_decompress(p)
                        if "crx" in low or re.search(r"\.\d{2}d$", low):
                            self.q.put("  检测到 Hatanaka 压缩，再解一层…")
                            p = mod._hatanaka_decompress(p)
                    except Exception as e:
                        self.q.put("  ⚠ 解压失败（{}），已保留原始文件：{}".format(e, p))
                        p = dest
                    self.q.put("  ✔ 就绪：{}".format(p))
                    files.append(p)
                    pairs.append((kind, p))
            except Exception:
                for line in traceback.format_exc().splitlines():
                    self.q.put(line)
            self.q.put(("__DL_DL__", files, errs, outdir, pairs))

        threading.Thread(target=worker, daemon=True).start()

    def _dl_dl_done(self, files, errs, outdir, pairs=None):
        self.dl_running = False
        self.btn_dl_go.config(state=tk.NORMAL)
        self.btn_dl_search.config(state=tk.NORMAL)
        self._busy(False)
        msg = "下载完成：{} 个文件就绪".format(len(files))
        if errs:
            msg += "，{} 个失败".format(len(errs))
        self.dl_status.set(msg + " → " + outdir)
        self.status.set(msg)
        self._dot(COLORS["ok"] if files else COLORS["err"])
        self._say("✔ " + msg, "ok")
        if files and self.dl_fill.get():
            self._dl_autofill(outdir, pairs or [])
            self.nb.select(self.page_qc)

    def _dl_autofill(self, outdir, pairs=None):
        """把下载目录里的观测/导航自动填进检测设置。
        优先用下载时记录的 kind（obs3/obs2/nav_mixed/nav_gps）精确匹配，
        缺失时再用目录扫描兜底；同时填上站名。"""
        obs = nav = None
        for kind, p in (pairs or []):
            if not kind or not p:
                continue
            k = str(kind)
            if obs is None and k.startswith("obs"):
                obs = p
            elif nav is None and k.startswith("nav"):
                nav = p
        # 兜底：pairs 没带全，用目录扫描补充（兼容手动下载的目录）
        if obs is None or nav is None:
            allf = sorted(f for f in os.listdir(outdir)
                          if os.path.isfile(os.path.join(outdir, f)))
            for f in allf:
                fl = f.lower()
                p = os.path.join(outdir, f)
                if obs is None and (fl.endswith((".25o", ".obs", ".yy")) or
                                   (fl.endswith(".rnx") and fl.endswith("_mo.rnx"))):
                    obs = p
                elif nav is None and (fl.endswith((".25n", ".25g", ".25p", ".25l")) or
                                     (fl.endswith(".rnx") and
                                      (fl.endswith("_mn.rnx") or "brdc" in fl))):
                    nav = p
            if obs is None:
                for f in allf:
                    if f.lower().endswith(".rnx") and not f.lower().endswith("_mn.rnx"):
                        obs = os.path.join(outdir, f)
                        break
        if obs:
            self.an_obs.set(obs)
        if nav:
            self.an_nav.set(nav)
        # 顺手把站名填好（下载时已知）
        st = self.dl_site.get().strip().upper()
        if st and not self.an_site.get().strip():
            self.an_site.set(st)
        self._say("已自动填入检测设置：观测 {}；导航 {}".format(
            os.path.basename(obs) if obs else "（无）",
            os.path.basename(nav) if nav else "（无）"), "ok")
        self._say("已切到『② 质量检测』页，直接点『运行质量检测』即可。", "ok")

    def _dl_open_dir(self):
        os.makedirs(DL_ROOT, exist_ok=True)
        os.startfile(DL_ROOT)

    # ---------- 页签②：质量检测 ----------
    def _build_qc_cards(self):
        self.an_obs = tk.StringVar()
        self.an_nav = tk.StringVar()
        self.an_exe = tk.StringVar()
        self.an_site = tk.StringVar()
        self.an_t0 = tk.StringVar()
        self.an_t1 = tk.StringVar()
        self.an_int = tk.StringVar(value="30")
        self.an_cut = tk.StringVar(value="10")
        self.an_fmt = tk.StringVar(value="JPG")
        self.an_plots = {"summary": tk.BooleanVar(value=True),
                         "ratio": tk.BooleanVar(value=True),
                         "multipath": tk.BooleanVar(value=True),
                         "elevation": tk.BooleanVar(value=True),
                         "skyplot": tk.BooleanVar(value=True),
                         "visibility": tk.BooleanVar(value=True),
                         "snr": tk.BooleanVar(value=False)}

        card = Card(self.page_qc, "检测设置")
        card.pack(fill=tk.X, padx=SP["l"], pady=(SP["m"], 0))
        body = tk.Frame(card.inner, bg=COLORS["card"])
        body.pack(fill=tk.X, padx=SP["l"], pady=(0, SP["m"] + 2))
        body.columnconfigure(1, weight=1)

        exe0 = next((p for p in EXE_CANDIDATES if os.path.isfile(p)), "")
        if exe0:
            self.an_exe.set(exe0)

        def brow(r, label, var, title, ft):
            tk.Label(body, text=label, width=12, anchor="e", bg=COLORS["card"],
                     fg=COLORS["muted"], font=(FONT, 9)
                     ).grid(row=r, column=0, sticky="e", padx=(0, SP["m"]),
                            pady=(SP["xs"], 0))
            ttk.Entry(body, textvariable=var).grid(
                row=r, column=1, sticky="ew", padx=(0, SP["s"]),
                pady=(SP["xs"], 0))
            RButton(body, "浏览…",
                    lambda: self._pick(var, title, ft)).grid(
                row=r, column=2, pady=(SP["xs"], 0))

        brow(0, "Anubis.exe", self.an_exe, "选 Anubis.exe",
             [("Anubis", "Anubis.exe"), ("All", "*.*")])
        brow(1, "观测文件", self.an_obs, "选观测文件",
             [("观测", "*.25o *.??o *.rnx *.obs"), ("All", "*.*")])
        brow(2, "广播星历", self.an_nav, "选广播星历（可选）",
             [("星历", "*.??n *.rnx *.*nav"), ("All", "*.*")])
        tk.Label(body, text="（可选，建议提供：有星历才出天空图/多路径图）",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).grid(row=2, column=1, sticky="w", padx=(SP["s"], 0),
                        pady=(0, SP["xs"]))

        # 测站 + 起止时间
        def ent(parent, var, w):
            return ttk.Entry(parent, textvariable=var, width=w)

        auto = tk.Frame(body, bg=COLORS["card"])
        auto.grid(row=3, column=1, columnspan=2, sticky="w",
                  pady=(SP["xs"], 0))
        tk.Label(auto, text="测站", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        ent(auto, self.an_site, 6).pack(side=tk.LEFT, padx=(SP["s"], 2))
        tk.Label(auto, text="（留空=自动）", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 8)).pack(side=tk.LEFT)
        tk.Label(auto, text="起", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 2))
        ent(auto, self.an_t0, 18).pack(side=tk.LEFT)
        tk.Label(auto, text="止", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["s"], 2))
        ent(auto, self.an_t1, 18).pack(side=tk.LEFT)
        tk.Label(auto, text="（留空=全天）", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 8)).pack(side=tk.LEFT)
        tk.Label(body, text="测站/时间", width=12, anchor="e", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)
                 ).grid(row=3, column=0, sticky="e", padx=(0, SP["m"]),
                        pady=(SP["xs"], 0))

        # 采样间隔 / 截止高度角 / 图片格式
        opt = tk.Frame(body, bg=COLORS["card"])
        opt.grid(row=4, column=1, columnspan=2, sticky="w",
                 pady=(SP["s"], 0))
        tk.Label(opt, text="采样间隔", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        ent(opt, self.an_int, 5).pack(side=tk.LEFT, padx=(SP["s"], 2))
        tk.Label(opt, text="秒", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Label(opt, text="截止高度角", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 2))
        ent(opt, self.an_cut, 4).pack(side=tk.LEFT, padx=(SP["s"], 2))
        tk.Label(opt, text="°", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT)
        tk.Label(opt, text="图片格式", bg=COLORS["card"], fg=COLORS["muted"],
                 font=(FONT, 9)).pack(side=tk.LEFT, padx=(SP["l"], 2))
        ttk.Combobox(opt, textvariable=self.an_fmt, width=6, state="readonly",
                     values=("PNG", "JPG", "SVG", "PDF")).pack(side=tk.LEFT)
        tk.Label(body, text="处理参数", width=12, anchor="e", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)
                 ).grid(row=4, column=0, sticky="e", padx=(0, SP["m"]),
                        pady=SP["s"])

        # 出图内容
        rpl = tk.Frame(body, bg=COLORS["card"])
        rpl.grid(row=5, column=1, columnspan=2, sticky="w",
                 pady=(SP["s"], 0))
        for k, name in (("summary", "质量总览"), ("ratio", "完整率"),
                        ("multipath", "多路径"), ("elevation", "高度角分布"),
                        ("skyplot", "天空图"), ("visibility", "起落弧段"),
                        ("snr", "信噪比")):
            CCheck(rpl, name, self.an_plots[k]).pack(side=tk.LEFT,
                                                     padx=(0, SP["m"]))
        tk.Label(body, text="出图内容", width=12, anchor="e", bg=COLORS["card"],
                 fg=COLORS["muted"], font=(FONT, 9)
                 ).grid(row=5, column=0, sticky="e", padx=(0, SP["m"]),
                        pady=SP["s"])
        tk.Label(body, text="默认勾前 6 项；信噪比图数据量大、耗时长，按需开。",
                 bg=COLORS["card"], fg=COLORS["muted"], font=(FONT, 8)
                 ).grid(row=6, column=1, sticky="w", padx=(SP["s"], 0),
                        pady=(SP["xs"], 0))

        # ---- 操作卡片（主按钮大而醒目，次要/工具操作弱化，主次分明）----
        ops = Card(self.page_qc, "操作")
        ops.pack(fill=tk.X, padx=SP["l"], pady=SP["m"])
        bar1 = tk.Frame(ops.inner, bg=COLORS["card"])
        bar1.pack(fill=tk.X, padx=SP["l"], pady=(0, SP["m"]))
        self.btn_run = RButton(bar1, "▶  运行质量检测", self.run_qc,
                               kind="primary")
        self.btn_run.pack(side=tk.LEFT, padx=(0, SP["s"]))
        RButton(bar1, "📄 生成质量总结", self.gen_summary).pack(side=tk.LEFT,
                                                             padx=(0, SP["s"]))
        RButton(bar1, "填入示例数据(ACRE)", self.fill_sample).pack(side=tk.LEFT)
        tk.Frame(bar1, bg=COLORS["border"], width=1, height=26
                 ).pack(side=tk.LEFT, fill=tk.Y, padx=SP["m"], pady=3)
        RButton(bar1, "打开结果目录", self.open_out, kind="ghost").pack(side=tk.LEFT)
        RButton(bar1, "← 去下载数据", self._goto_dl, kind="success").pack(
            side=tk.RIGHT)

    # ---------- 小工具 ----------
    def _pick(self, var, title, ft):
        p = filedialog.askopenfilename(title=title, filetypes=ft)
        if p:
            var.set(p)

    def _say(self, text, tag=None):
        self.log_txt.config(state=tk.NORMAL)
        self.log_txt.insert(tk.END, text + "\n",
                            tag if tag in ("err", "ok") else None)
        # 日志限长：批量处理动辄上万行，Tk Text 无限膨胀会把界面撑卡
        self._say_n = getattr(self, "_say_n", 0) + 1
        if self._say_n % 2000 == 0:
            self._trim_text(self.log_txt)
        self.log_txt.see(tk.END)
        self.log_txt.config(state=tk.DISABLED)

    @staticmethod
    def _trim_text(widget, keep=2000, limit=3000):
        """Text 超过 limit 行时删掉最旧的，只保留最近 keep 行（防界面卡死）。"""
        try:
            total = int(widget.index("end-1c").split(".")[0])
            if total > limit:
                widget.delete("1.0", "{}.0".format(total - keep))
        except Exception:
            pass

    def _say_batch(self, text):
        """批量处理专属实时日志框（不抢占主日志区，限长防卡）。"""
        w = getattr(self, "b_log", None)
        if w is None:
            return
        w.config(state=tk.NORMAL)
        w.insert(tk.END, text + "\n")
        self.b_log_n = getattr(self, "b_log_n", 0) + 1
        if self.b_log_n % 2000 == 0:
            self._trim_text(w)
        w.see(tk.END)
        w.config(state=tk.DISABLED)

    def open_out(self):
        os.makedirs(OUT_ROOT, exist_ok=True)
        os.startfile(OUT_ROOT)

    def fill_sample(self):
        d = os.path.join(BASE, "sample_data", "Anubis_ACRE_2025202")
        obs = nav = None
        if os.path.isdir(d):
            for f in os.listdir(d):
                low = f.lower()
                if low.endswith((".25o", ".o")):
                    obs = os.path.join(d, f)
                elif low.startswith("brdc"):
                    nav = os.path.join(d, f)
        if not obs:
            messagebox.showerror("示例数据缺失",
                                 f"没找到示例观测文件，期望在：\n{d}")
            return
        self.an_obs.set(obs)
        if nav:
            self.an_nav.set(nav)
        for v in (self.an_site, self.an_t0, self.an_t1):
            v.set("")
        self.status.set("已填入示例 ACRE")
        self._dot(COLORS["ok"])
        self._say("已填入示例：ACRE 站 2025-07-20 全天，直接点『运行质量检测』。", "ok")

    # ---------- 运行 ----------
    def gen_summary(self):
        """对已有结果目录（或手动选的 .xtr）生成质量总结 HTML。"""
        if self.running:
            messagebox.showinfo("忙", "有任务正在运行，请先等它结束。")
            return
        xtr = None
        cand = getattr(self, "_last_out", None)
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
        out_dir = os.path.dirname(xtr)
        self._say("=" * 66)
        self._say(f"[{time.strftime('%H:%M:%S')}] 生成质量总结")
        self._say(f"报告：{xtr}")
        self.running = True
        self.btn_run.config(state=tk.DISABLED)
        self.status.set("正在生成总结…")
        self._busy(True)

        def runner():
            rc = 1
            try:
                mod = self._load_summary()
                if mod is None:
                    raise RuntimeError("找不到核心模块 qc_summary.py，期望在：\n"
                                       + QC_SUMMARY)
                p = mod.generate_summary(
                    xtr, img_dir=out_dir,
                    log=lambda s: self.q.put(str(s)))
                if p:
                    self.q.put(("__SUMMARY_OK__", p))
                    rc = 0
            except Exception:
                for line in traceback.format_exc().splitlines():
                    self.q.put(line)
            self.q.put(("__DONE__", rc))

        threading.Thread(target=runner, daemon=True).start()

    def run_qc(self):
        if self.running:
            messagebox.showinfo("忙", "有任务正在运行，请先等它结束。")
            return
        obs = self.an_obs.get().strip()
        if not obs or not os.path.isfile(obs):
            messagebox.showerror("缺观测文件", "请先选择观测文件（RINEX o / rnx）。")
            return
        nav = self.an_nav.get().strip() or None
        if nav and not os.path.isfile(nav):
            messagebox.showerror("星历不存在", f"广播星历文件不存在：\n{nav}")
            return
        exe = self.an_exe.get().strip()
        if not exe or not os.path.isfile(exe):
            messagebox.showerror("缺 Anubis.exe",
                                 "没找到 Anubis.exe，请手动浏览选择。")
            return
        for t in (self.an_t0.get().strip(), self.an_t1.get().strip()):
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
        fmt = (self.an_fmt.get() or "JPG").strip().lower()
        if fmt not in ("png", "jpg", "jpeg", "svg", "pdf"):
            fmt = "jpg"

        out = os.path.join(OUT_ROOT,
                           "anubis_" + time.strftime("%Y%m%d_%H%M%S"))
        self._last_out = out
        kw = dict(obs=obs, nav=nav, exe=exe,
                  site=self.an_site.get().strip() or None,
                  beg=self.an_t0.get().strip() or None,
                  end=self.an_t1.get().strip() or None,
                  interval=itv, ele_cut=cut, out=out, fmt=fmt, plots=plots)

        self._say("=" * 66)
        self._say(f"[{time.strftime('%H:%M:%S')}] Anubis 数据质量检测")
        self._say(f"输出目录：{out}")
        self._say("=" * 66)
        self.running = True
        self.btn_run.config(state=tk.DISABLED)
        self.status.set("正在运行…")
        self._busy(True)
        self._preview_clear()

        def runner():
            rc = 1
            try:
                mod = self._load_core()
                if mod is None:
                    raise RuntimeError("找不到核心模块 anubis_qc.py，期望在：\n"
                                       + ANUBIS_QC)
                rc = mod.run_all(log=lambda s: self.q.put(str(s)), **kw)
            except Exception:
                for line in traceback.format_exc().splitlines():
                    self.q.put(line)
            self.q.put(("__DONE__", rc))

        threading.Thread(target=runner, daemon=True).start()

    def _load_core(self):
        try:
            if not os.path.isfile(ANUBIS_QC):
                return None
            import importlib.util
            spec = importlib.util.spec_from_file_location("anubis_qc", ANUBIS_QC)
            mod = importlib.util.module_from_spec(spec)
            sys.modules["anubis_qc"] = mod
            spec.loader.exec_module(mod)
            return mod
        except Exception:
            return None

    def _load_summary(self):
        try:
            if not os.path.isfile(QC_SUMMARY):
                return None
            import importlib.util
            spec = importlib.util.spec_from_file_location("qc_summary",
                                                          QC_SUMMARY)
            mod = importlib.util.module_from_spec(spec)
            sys.modules["qc_summary"] = mod
            spec.loader.exec_module(mod)
            return mod
        except Exception:
            return None

    def _pump(self):
        try:
            n = 0
            while n < 200:
                item = self.q.get_nowait()
                n += 1
                if isinstance(item, tuple) and item and item[0] == "__DONE__":
                    self._finish(item[1])
                elif isinstance(item, tuple) and item and item[0] == "__DL_SEARCH__":
                    self._dl_search_done(*item[1:])
                elif isinstance(item, tuple) and item and item[0] == "__DL_DL__":
                    self._dl_dl_done(*item[1:])
                elif isinstance(item, tuple) and item and item[0] == "__BATCH_PROGRESS__":
                    self._batch_progress(*item[1:])
                elif isinstance(item, tuple) and item and item[0] == "__BATCH_DONE__":
                    self._batch_done(*item[1:])
                elif isinstance(item, tuple) and item and item[0] == "__BATCH_LOG__":
                    self._say_batch(item[1])
                elif isinstance(item, tuple) and item and item[0] == "__BDL_PROGRESS__":
                    self._bdl_progress(*item[1:])
                elif isinstance(item, tuple) and item and item[0] == "__BDL_DONE__":
                    self._bdl_done(*item[1:])
                elif isinstance(item, tuple) and item and item[0] == "__SUMMARY_OK__":
                    self._summary_done(item[1])
                else:
                    tag = None
                    s = str(item)
                    if s.startswith("✗"):
                        tag = "err"
                    elif s.startswith("✔"):
                        tag = "ok"
                    self._say(s.rstrip(), tag)
        except queue.Empty:
            pass
        self.root.after(120, self._pump)

    def _finish(self, rc):
        self.running = False
        self.btn_run.config(state=tk.NORMAL)
        self._busy(False)
        self.status.set("完成，退出码 {}".format(rc))
        if rc == 0:
            self._dot(COLORS["ok"])
            self._say("✔ 全部完成。", "ok")
            self._preview_refresh()
            try:
                self.nb.select(self.page_pv)
            except Exception:
                pass
        else:
            self._dot(COLORS["err"])
            self._say("✗ 运行失败，请看上方日志排查。", "err")

    def _summary_done(self, path):
        self._say("✔ 质量总结：" + path, "ok")
        self._dot(COLORS["ok"])
        try:
            os.startfile(path)      # 直接用默认浏览器打开
        except Exception:
            pass

    # ---------- 下载页：年积日 → 日期 提示 ----------
    def _update_dl_date_hint(self, *a):
        try:
            y = int(self.dl_year.get().strip())
            d = int(self.dl_doy.get().strip())
            dd = dt.date(y, 1, 1) + dt.timedelta(days=d - 1)
            self.dl_date_hint.configure(text="→ {}".format(dd.isoformat()))
        except Exception:
            self.dl_date_hint.configure(text="")

    # ---------- 运行日志：全屏放大 / 导出 ----------
    def export_log(self):
        p = filedialog.asksaveasfilename(
            title="导出运行日志", defaultextension=".txt",
            initialfile="运行日志_{}.txt".format(
                dt.datetime.now().strftime("%Y%m%d_%H%M%S")),
            filetypes=[("文本", "*.txt"), ("All", "*.*")])
        if not p:
            return
        try:
            with open(p, "w", encoding="utf-8") as f:
                f.write(self.log_txt.get("1.0", tk.END))
            self._say("日志已导出：{}".format(p), "ok")
        except Exception as e:
            messagebox.showerror("导出失败", str(e))

    def _open_log_zoom(self):
        """把运行日志放大到全屏窗口（内容实时同步）；Esc / F11 退出。"""
        if getattr(self, "_log_zoom_win", None) is not None and \
                self._log_zoom_win.winfo_exists():
            self._log_zoom_win.lift()
            self._log_zoom_win.focus_force()
            return
        win = tk.Toplevel(self.root)
        win.title("运行日志 · 全屏（Esc / F11 退出）")
        win.configure(bg=COLORS["bg"])
        win.transient(self.root)
        tb = tk.Frame(win, bg=COLORS["card"])
        tb.pack(fill=tk.X)
        tk.Label(tb, text="⛶ 运行日志（全屏）", bg=COLORS["card"],
                 fg=COLORS["text"], font=(FONT, 10, "bold")
                 ).pack(side=tk.LEFT, padx=SP["l"], pady=SP["s"])
        RButton(tb, "退出全屏", self._zoom_toggle_fs, kind="ghost"
                ).pack(side=tk.RIGHT, padx=(0, SP["s"]))
        RButton(tb, "关闭", self._close_log_zoom, kind="ghost"
                ).pack(side=tk.RIGHT, padx=(0, SP["s"]))
        txt = scrolledtext.ScrolledText(
            win, wrap=tk.WORD, font=(FONT, self._zoom_font),
            bg=COLORS["card"], fg=COLORS["text"],
            insertbackground=COLORS["text"], relief="flat", borderwidth=0,
            highlightthickness=1, highlightbackground=COLORS["border"])
        txt.pack(fill=tk.BOTH, expand=True, padx=SP["l"], pady=(0, SP["s"]))
        for t, col in (("err", COLORS["err"]), ("ok", COLORS["ok"]),
                       ("info", COLORS["primary"]), ("warn", COLORS["warn"])):
            txt.tag_config(t, foreground=col)
        txt.insert("1.0", self.log_txt.get("1.0", tk.END).rstrip("\n"))
        txt.configure(state=tk.DISABLED)
        txt.see(tk.END)
        bb = tk.Frame(win, bg=COLORS["bg"])
        bb.pack(fill=tk.X, padx=SP["l"], pady=(0, SP["m"]))
        RButton(bb, "A-", lambda: self._zoom_font_delta(-1), kind="ghost"
                ).pack(side=tk.LEFT)
        RButton(bb, "A+", lambda: self._zoom_font_delta(1), kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        RButton(bb, "复制全部", self._zoom_copy, kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        RButton(bb, "清空", self._zoom_clear, kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        RButton(bb, "导出 txt", self._zoom_export, kind="ghost"
                ).pack(side=tk.LEFT, padx=(SP["s"], 0))
        zauto = tk.BooleanVar(value=True)
        CCheck(bb, text="自动滚屏", variable=zauto).pack(side=tk.LEFT,
                                                         padx=(SP["l"], 0))
        tk.Label(bb, text="Esc / F11 切换全屏，双击也退出", bg=COLORS["bg"],
                 fg=COLORS["muted"], font=(FONT, 8)).pack(side=tk.RIGHT)
        self._log_zoom_win = win
        self._log_zoom_txt = txt
        self._log_zoom_auto = zauto
        win.bind("<Escape>", lambda e: self._close_log_zoom())
        win.bind("<F11>", lambda e: self._zoom_toggle_fs())
        win.bind("<Double-Button-1>", lambda e: self._zoom_toggle_fs())
        win.protocol("WM_DELETE_WINDOW", self._close_log_zoom)
        try:
            win.attributes("-fullscreen", True)
        except Exception:
            win.state("zoomed")

    def _zoom_toggle_fs(self):
        w = getattr(self, "_log_zoom_win", None)
        if not w or not w.winfo_exists():
            return
        self._zoom_fs = not getattr(self, "_zoom_fs", True)
        try:
            w.attributes("-fullscreen", self._zoom_fs)
        except Exception:
            w.state("zoomed" if self._zoom_fs else "normal")

    def _close_log_zoom(self):
        w = getattr(self, "_log_zoom_win", None)
        if w and w.winfo_exists():
            try:
                w.destroy()
            except Exception:
                pass
        self._log_zoom_win = None

    def _zoom_font_delta(self, delta):
        w = getattr(self, "_log_zoom_win", None)
        if not w or not w.winfo_exists():
            return
        self._zoom_font = max(8, min(28, self._zoom_font + delta))
        self._log_zoom_txt.configure(font=(FONT, self._zoom_font))

    def _zoom_copy(self):
        txt = getattr(self, "_log_zoom_txt", None)
        if not txt or not txt.winfo_exists():
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(txt.get("1.0", tk.END))
        except Exception:
            pass

    def _zoom_clear(self):
        txt = getattr(self, "_log_zoom_txt", None)
        if txt and txt.winfo_exists():
            txt.configure(state=tk.NORMAL)
            txt.delete("1.0", tk.END)
            txt.configure(state=tk.DISABLED)
        try:
            self.log_txt.delete("1.0", tk.END)
        except Exception:
            pass

    def _zoom_export(self):
        txt = getattr(self, "_log_zoom_txt", None)
        if not txt or not txt.winfo_exists():
            return
        p = filedialog.asksaveasfilename(
            title="导出日志", defaultextension=".txt",
            initialfile="运行日志_{}.txt".format(
                dt.datetime.now().strftime("%Y%m%d_%H%M%S")),
            filetypes=[("文本", "*.txt"), ("All", "*.*")])
        if not p:
            return
        try:
            with open(p, "w", encoding="utf-8") as f:
                f.write(txt.get("1.0", tk.END))
        except Exception as e:
            messagebox.showerror("导出失败", str(e))

    # ---------- 页签④：批量处理 ----------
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

    def _build_batch_tab(self):
        cd = Card(self.page_batch, "批量处理 —— 选一个装有若干观测文件的文件夹，"
                  "一键并行跑完所有站，并出对比分析报告")
        cd.pack(fill=tk.X, padx=SP["l"], pady=(SP["m"], 0))
        body = tk.Frame(cd.inner, bg=COLORS["card"])
        body.pack(fill=tk.BOTH, expand=True, pady=(0, SP["m"]), padx=SP["l"])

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

        self._build_batch_download_card()

    def _build_batch_download_card(self):
        """批量下载卡片：多测站 × 多天 → BKG，落成和批量检测一致的大包结构。"""
        cd = Card(self.page_batch, "批量下载 —— 填多个测站 + 年 + 年积日范围，"
                  "从 BKG 公共镜像批量抓取观测 + 广播星历（自动 Hatanaka 解压）")
        cd.pack(fill=tk.X, padx=SP["l"], pady=(SP["m"], 0))
        inner = cd.inner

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

    def run_batch_qc(self):
        if self.running:
            messagebox.showinfo("忙", "有任务正在运行，请先等它结束。")
            return
        if self.bdl_running:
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
        self._busy(True)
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
                w.config(state=tk.NORMAL)
                w.delete("1.0", tk.END)
                w.config(state=tk.DISABLED)
                self.b_log_n = 0

    def _batch_done(self, out_root, ok):
        self.running = False
        self._busy(False)
        if out_root and os.path.isdir(out_root):
            self._batch_out_root = out_root
            self.b_status.config(text="完成 → {}".format(os.path.basename(out_root)))
            self._dot(COLORS["ok"])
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
            self._dot(COLORS["err"])
            self._say("✗ 批量处理失败或被中断，请看上方日志。", "err")

    # ---------- 页签④：批量下载 ----------
    def run_batch_download(self):
        if self.running or self.dl_running or self.bdl_running:
            messagebox.showinfo("忙", "有任务正在运行，请先等它结束。")
            return
        mod = self._load_fetch()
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
        self._busy(True)
        self.b_btn_dl.config(state=tk.DISABLED)
        self.bdl_tree.delete(*self.bdl_tree.get_children())
        self.bdl_status.config(text="下载中…（{} 个任务）".format(len(items)))
        self._say("=" * 66)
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
            for line in traceback.format_exc().splitlines():
                self.q.put(line)
            self.q.put(("__BDL_DONE__", None, 0, 0))

    def stop_batch_download(self):
        if not self.bdl_running:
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
        self._busy(False)
        self.b_btn_dl.config(state=tk.NORMAL)
        if out_root and os.path.isdir(out_root):
            self._bdl_out_root = out_root
            self.bdl_status.config(text="完成：成功 {}/{}".format(n_ok, n_all))
            self._dot(COLORS["ok"])
            self._say("✔ 批量下载完成：成功 {} / {}，目录：{}".format(
                n_ok, n_all, out_root), "ok")
            self._say("失败的站（如有）见目录里的 未成功清单.txt", "info")
            # 自动填到批量处理的数据文件夹，直接开跑
            self.b_folder.set(out_root)
            self._say("已自动填到上方『数据文件夹』，点『▶ 开始批量处理』即可。", "ok")
        else:
            self.bdl_status.config(text="失败 / 中断")
            self._dot(COLORS["err"])
            self._say("✗ 批量下载失败或被中断，请看上方日志。", "err")


    # ---------- 结果预览（独立标签页，网格缩略图，对齐大工具箱）----------
    def _build_preview_tab(self):
        f = self.page_pv
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)
        bar = tk.Frame(f, bg=COLORS["card"])
        bar.grid(row=0, column=0, sticky="ew", padx=SP["l"], pady=(SP["m"], 0))
        RButton(bar, "刷新预览", self._preview_refresh, kind="ghost"
                ).pack(side=tk.LEFT, padx=(0, SP["s"]))
        RButton(bar, "打开输出目录", self.open_out, kind="ghost"
                ).pack(side=tk.LEFT, padx=(0, SP["s"]))
        RButton(bar, "清空预览", self._preview_clear, kind="ghost"
                ).pack(side=tk.LEFT)
        self.preview_hint = tk.Label(bar, text="还没有图", bg=COLORS["card"],
                                     fg=COLORS["muted"], font=(FONT, 9))
        self.preview_hint.pack(side=tk.RIGHT)
        cv = tk.Canvas(f, bg=COLORS["bg"], highlightthickness=0)
        cv.grid(row=1, column=0, sticky="nsew",
                padx=SP["l"], pady=(SP["s"], SP["m"]))
        sb = ttk.Scrollbar(f, orient=tk.VERTICAL, command=cv.yview)
        sb.grid(row=1, column=1, sticky="ns", pady=(SP["s"], SP["m"]))
        cv.configure(yscrollcommand=sb.set)
        grid = tk.Frame(cv, bg=COLORS["bg"])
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
            grid, text="还没有图\n\n质量检测完成后，结果图会自动显示在这里\n"
                      "（单击缩略图用系统看图器打开）",
            bg=COLORS["bg"], fg=COLORS["muted"], font=(FONT, 10), justify="center")
        self.preview_empty.grid(row=0, column=0, columnspan=4, pady=60)
        self.preview_canvas = cv
        self.preview_grid = grid
        self.preview_cells = []
        self._preview_ncols = 0
        self._preview_paths = []
        self._preview_imgs = []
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
            rel = os.path.relpath(path, OUT_ROOT)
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
        self.preview_cells.append(cell)
        self._preview_relayout()
        self._preview_update_hint()

    def _collect_preview_paths(self, limit=60):
        """返回输出目录（含子目录）里所有图片路径（按修改时间倒序、限数）。"""
        paths = []
        if os.path.isdir(OUT_ROOT):
            for root, _, files in os.walk(OUT_ROOT):
                for fn in files:
                    if fn.lower().endswith((".png", ".jpg", ".jpeg")):
                        paths.append(os.path.join(root, fn))
        paths.sort(key=os.path.getmtime, reverse=True)
        return paths[:limit]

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
            text="还没有图\n\n质量检测完成后，结果图会自动显示在这里\n"
                 "（单击缩略图用系统看图器打开）",
            bg=COLORS["bg"], fg=COLORS["muted"], font=(FONT, 10), justify="center")
        self.preview_empty.grid(row=0, column=0, columnspan=4, pady=60)

    def _preview_refresh(self):
        """清空后重新加载输出目录里所有图（不依赖本次出图），按最新优先。"""
        self._preview_clear()
        for p in self._collect_preview_paths():
            self._preview_add(p)
        try:
            self.preview_canvas.yview_moveto(0)
        except Exception:
            pass
        if not self._preview_paths:
            self._say("（没有可预览的图片）")
        else:
            self._say("已在『结果预览』页显示 {} 张图，单击看大图。".format(
                len(self._preview_paths)), "ok")

    def _preview_update_hint(self):
        n = len(self._preview_paths)
        if n == 0:
            self.preview_hint.configure(
                text="还没有图 · 出图后自动显示，最新优先")
        else:
            self.preview_hint.configure(
                text="共 {} 张 · 最新优先 · 单击用系统看图器打开".format(n))


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "启动日志.txt")
        with open(_LOG, "a", encoding="utf-8") as f:
            f.write("\n[%s] GUI 异常：\n" % time.strftime("%H:%M:%S"))
            traceback.print_exc(file=f)
        raise
