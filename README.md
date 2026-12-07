# GNSS 自动化工具链

把 GREAT-PVT / Anubis / RTKLIB 串成一条能无人值守跑几百个测站的 GNSS PPP 与质量分析流水线。

> An unattended batch-processing pipeline for GNSS PPP & quality analysis — chaining GREAT-PVT / Anubis / RTKLIB over hundreds of stations with checkpoint resume.

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](great-pvt-batch/LICENSE)
[![Python](https://img.shields.io/badge/Python-3.8%2B-blue.svg)](https://www.python.org/)
[![English](https://img.shields.io/badge/English-README-blue.svg)](README_EN.md)

**文档**：[使用说明 USAGE.html](USAGE.html) · [English](USAGE_EN.html) —— 单页自包含，含界面预览、文件清单、命令示例与环境变量表
**下载通道实测**：[FINDINGS_20261207.html](FINDINGS_20261207.html) · [English](FINDINGS_20261207_EN.html) —— CDDIS / 武大 IGS / GitHub 各通道的可用性结论

## 这是干嘛的

做 GNSS 精密单点定位（PPP）或数据质量分析时，一个实验常常要处理几百个测站、几十天的数据，还要比较不同星座组合的精度。手工一站站下载、改配置、跑解算、查质量、画图，慢且易错，中途断了还得从头来。

这套工具链专门解决这个问题：

- 给谁用：做 GNSS PPP、多星座定位、观测数据质量分析的科研人员和研究生。
- 解决什么：把「下载数据 → 批量解算 → 质量检核 → 结果出图」整条流程自动化，几百站批量跑，中断能续跑。
- 怎么做到的：调度、解析、下载、绘图、图形界面全部自研；解算内核仍用成熟的开源引擎，通过命令行子进程调用。

一句话：它不是新的定位算法，而是把现有引擎组装成「能无人值守跑大批量实验」的工程化工具。

## 三个子项目

| 子项目 | 定位 | 依赖引擎 |
|---|---|---|
| [gnss-data-tools](gnss-data-tools/) | 数据获取与通用算法：多源下载、高度角/方位角计算、纯 Python SPP、画图 | 无（纯自研） |
| [anubis-batch-qc](anubis-batch-qc/) | Anubis 质量检核自动化：批处理调度、报告解析、质量分级汇总、GUI | Anubis（GPL） |
| [great-pvt-batch](great-pvt-batch/) | 解算批处理流水线：主控/Worker、断点续跑、解算 GUI、结果分析出图 | GREAT-PVT、RTKLIB |

## 分层关系

```
数据获取与算法层  gnss-data-tools   ← 纯自研，谁都能用
        │
        ├── 质量检核层  anubis-batch-qc   ──调用──>  Anubis.exe
        │
        └── 解算调度层  great-pvt-batch   ──调用──>  GREAT-PVT / RTKLIB
```

三层共用 `gnss-data-tools` 里的下载与算法模块；上层通过命令行子进程调用 GPL 引擎，属于独立程序协作，**不构成 GPL 衍生作品**。

## 核心能力

- 多站、多天、15 种星座组合的批量 PPP 解算，无人值守
- 断点续跑（唯一键 + 状态持久化）、原子写入、磁盘余量守卫
- Anubis 批量质检：完整率 / 周跳率 / 多路径率分级，自包含 HTML 报告
- 多源数据下载：BKG / 武大 IGS / NASA CDDIS 三源冗余、自动 Hatanaka 解压
- 纯 Python 单点定位引擎与卫星高度角/方位角计算（零外部引擎依赖）

## 协议与合规

**自研代码为 MIT**，详见各子目录 `LICENSE`：可自由使用、修改、商用，只需保留版权与许可声明。

**第三方引擎不随仓库分发**。GREAT-PVT（GPLv3）、G-Nut/Anubis（GPL）、RTKLIB（GPL 系）需你自行从官方获取。本仓库只通过命令行子进程调用它们，不链接、不修改、不捆绑其代码，**不构成 GPL 衍生作品**，MIT 部分可保持自己的许可。若你把引擎与本工具打包进同一分发包，那部分须遵循引擎协议。

**不含数据与凭据**：仓库内无观测数据、SP3 产品、`earthdata.txt` 等文件（已写入 `.gitignore`），CDDIS 账号通过环境变量读取。

## 运行配置

需要 Python 3.8+。核心调度、下载、解析只用标准库，绘图脚本另需 `matplotlib`（`pip install -r requirements.txt`）。

各子项目默认相对脚本目录运行，无写死盘符；要指向自己的工程目录，用环境变量覆盖（`GNSS_BASE`、`GNSS_PVT_PKG`、`GNSS_ANUBIS_PKG`、`ANUBIS_EXE` 等，完整表见 [USAGE.html#env](USAGE.html#env)）。少数历史默认值（样例测站 `BJFS_2025080`、2025 年 DOY 80）保留在 `gx_run.py` / `gx_worker.py`，用 `GNSS_SAMPLE` / `GNSS_YEAR` / `GNSS_DOY` 覆盖即可。

## 交流与反馈

- Issues：在本仓库 Issues 页公开提问或报告问题。
- Discussions：在本仓库 Discussions 页像论坛一样发帖交流（已开启）。
