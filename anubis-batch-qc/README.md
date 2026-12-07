# Anubis Batch QC

> Anubis 单次检查好用，但几十上百站的报告得有人批量跑、自动汇总——补的就是这一环。

G-Nut/Anubis 观测数据质量检核的批处理与汇总工具。本仓库只含**自研的调度、解析与汇总代码**——通过命令行调用 Anubis 并解析其 `.xtr` 文本报告，不构成 Anubis 的衍生作品。

> 本仓库不含 Anubis 程序本体。请自行从官方渠道获取，并遵守其 GNU GPL 协议。

## 包含什么

| 文件 | 作用 |
|---|---|
| `Anubis质量检测GUI.py` | 图形界面：单站处理 / 质量预览 / 报告查看 / 批量处理四个页签，输出天空图、多路径、高度角分布等质量图 |
| `batch_qc.py` | 批量检测调度：扫描观测与导航文件、按日期配对、准备输入、逐站调用 Anubis |
| `anubis_qc.py` | `.xtr` 报告解析：提取各质量指标段、多报告汇总 CSV、生成质量图；处理非 ASCII 路径与 GLONASS 偏差头 |
| `qc_summary.py` | 质量分级与汇总：按系统统计指标，计算完整率/周跳率/多路径率，生成图片内嵌的自包含 HTML 报告 |

## 依赖

- Python 3（标准库 + matplotlib）
- G-Nut/Anubis 命令行程序（**需自备，另行安装**）

## 用法

```bash
python Anubis质量检测GUI.py          # 打开图形界面
python batch_qc.py --help            # 命令行批量检测
```

用 GUI 时，先在设置里指向你的 `Anubis.exe` 路径。批量检测产物：逐站指标表、多站对比图、质量分级统计与自包含 HTML 报告。

路径可不写死：用环境变量 `ANUBIS_EXE` 指定 Anubis 程序、`GNSS_ANALYSIS_CODE` 指定分析代码目录、`ANUBIS_DIAG_FILE` 指定诊断输出位置；不设则自动在相对目录中查找。

## 协议

本仓库自研代码采用 PolyForm Noncommercial 1.0.0——**允许非商业使用，禁止商业使用与售卖**，详见 [LICENSE](LICENSE)。Anubis 本体为 GNU GPL，其协议不适用于本仓库代码，但使用 Anubis 时须遵守其自身协议。
