# GNSS 自动化工具链（开源仓库集）

> An unattended batch-processing pipeline for GNSS PPP & quality analysis — chaining GREAT-PVT / Anubis / RTKLIB over hundreds of stations with checkpoint resume.
>
> 把 GREAT-PVT / Anubis / RTKLIB 串成一条能无人值守跑几百个测站的自动化流水线。

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](great-pvt-batch/LICENSE)
[![Python](https://img.shields.io/badge/Python-3.8%2B-blue.svg)](https://www.python.org/)
[![English](https://img.shields.io/badge/English-Documentation-blue.svg)](README_EN.md)

> 完整使用文档（图文/单页 HTML）：[中文版 USAGE.html](USAGE.html) · [English USAGE_EN.html](USAGE_EN.html) —— 自包含，含界面预览、文件清单、命令示例与环境变量速查，直接用浏览器打开即可。
>
> 下载通道实测结论（2026-12-07）：[中文版 FINDINGS_20261207.html](FINDINGS_20261207.html) · [English FINDINGS_20261207_EN.html](FINDINGS_20261207_EN.html) —— CDDIS / 武大 IGS / GitHub 各下载通道实测结论与可行方案。
>
> Project overview in English: [README_EN.md](README_EN.md)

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

## 注意事项

- 引擎不打包：GREAT-PVT 为 GPLv3、Anubis 为 GPL、RTKLIB 属 GPL 系。本仓库只调用它们的命令行，不捆绑分发；否则整个分发包须按 GPL 开源。引擎请自行从官方获取并遵守各自协议。
- 不带数据与凭据：仓库里没有观测数据、SP3 产品、`earthdata.txt` 等凭据文件，且已写进 `.gitignore`；CDDIS 账号走环境变量读取。
- 无本机路径：写死的 `D:\` / `C:\Users\...` 等路径已清理为相对路径或环境变量；少数历史默认值（如样例测站 `BJFS_2025080`、年份 2025/DOY 80）在 `gx_run.py` / `gx_worker.py` 中保留，可用 `GNSS_SAMPLE` / `GNSS_YEAR` / `GNSS_DOY` 覆盖。
- 盲审注意：若论文仍在双盲评审，仓库作者信息可能暴露身份，建议匿名结束后再公开。
- 公网不可逆：上传即公开，删除后也可能被缓存；打包好的大 zip、exe、观测数据一律不要传。

## 开源协议

自研代码统一采用 **MIT** 协议，详见各仓库 `LICENSE`。第三方引擎与数据源各遵守其自身条款。

## 运行配置

各子项目默认相对脚本目录运行。需要指向自己的工程目录时，用环境变量覆盖（如 `GNSS_BASE`、`GNSS_PVT_PKG`、`GNSS_ANUBIS_PKG`、`GNSS_ASSETS`、`ANUBIS_EXE` 等）；只依赖标准库，绘图脚本另需 `matplotlib`（见根目录 `requirements.txt`）。完整变量表见 [USAGE.html](USAGE.html#env) 与各子项目 README。

## 交流与反馈

- Issues：在本仓库 Issues 页公开提问或报告问题。
- Discussions：在本仓库 Discussions 页像论坛一样发帖交流（已开启）。

## 状态

已整理并完成脱敏检查，推送到 GitHub：`zouzhouyyy/GNSS-Automation-Toolchain`。使用与依赖见上方文档链接。
