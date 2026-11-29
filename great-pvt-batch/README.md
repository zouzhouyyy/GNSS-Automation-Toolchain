# GREAT-PVT Batch Pipeline

> 引擎只管算一个站，这个仓库管的是「几百个站怎么无人值守地算完、断了还能接着算」。

围绕 GREAT-PVT 解算引擎自研构建的批处理框架：多站多天多星座组合的无人值守 PPP 解算、断点续跑、质量检核与结果汇总。本仓库只含**自研的调度与分析代码**，不含任何解算引擎本体。

> 依赖的引擎请自行获取并遵守各自协议：
> - GREAT-PVT（武汉大学 GREAT 团队，GPLv3）：https://github.com/GREAT-WHU/GREAT-PVT
> - RTKLIB（Tomoji Takasu，GPL 系）
> - G-Nut/Anubis（GNU GPL）

## 包含什么

| 文件 | 作用 |
|---|---|
| `gx_run.py` | 主控：任务分批、并发调度、断点续跑、原子写入、磁盘余量守卫、汇总报告 |
| `gx_worker.py` | 工作单元：单站单日的下载→选星历→识别星座→生成配置→调用解算→解析结果→质量指标全流程 |
| `gx_recover.py` | 失败任务恢复 |
| `_monitor.py` | 巡检：进度、覆盖率、进程存活判定（只监不控） |
| `GREAT_PVT启动器.py` | 解算图形界面：选主程序/数据/配置、一键解算、日志回显、结果出图 |
| `rtklib_batch.py` | RTKLIB 模式：环境自检、批量跑、结果统一归档 |
| `rtklib_tools.py` | RTKLIB 命令行工具封装（rnx2rtkp / convbin / str2str 子进程调用） |
| `ppp_analysis.py` | FLT 结果解析，计算 PPP 收敛与精度指标并绘图 |
| `ppp_truth.py` | 真值下载（IGb20 / EPN 日解）、速度归算与外符合比对 |
| `site_result_summary.py` | 双软件（GREAT/RTKLIB）结果归档、对真比对、出对比总览页 |

## 核心机制

- **断点续跑**：任务以“站名+年积日+组合”为唯一键持久化，重跑自动跳过已完成。
- **原子写入**：结果先写临时文件再 `os.replace`，任何时刻磁盘上的结果都完整。
- **磁盘守卫**：派活前检查余量，低于阈值主动收工；共享资产全局一份，绝不按站拷贝。

## 用法

```bash
python gx_run.py --total 400 --batch 100 --workers 8   # 批量解算（需先配置引擎与数据目录）
python gx_run.py --setup-only                          # 只准备共享资产
python gx_run.py --report-only                         # 只根据已有 csv 出总表
python GREAT_PVT启动器.py                              # 打开解算 GUI
```

## 本地路径配置

代码不含任何写死的本机路径。默认相对脚本所在目录运行；如需指向你自己的工程目录，用环境变量覆盖：

| 变量 | 含义 |
|---|---|
| `GNSS_BASE` | 工程根目录（默认脚本所在目录） |
| `GNSS_PVT_PKG` | GREAT-PVT 工具箱目录（含引擎与样例数据） |
| `GNSS_ANUBIS_PKG` | Anubis 工具箱目录 |
| `GNSS_ASSETS` | 共享资产目录（`_assets`） |
| `GNSS_MGX_DIR` | MGEX 精密产品目录 |
| `GNSS_PY` | Python 解释器（默认当前 `sys.executable`） |
| `ROOT` / `DRIVE` | `_monitor.py` 的工程根目录 / 监测磁盘 |

## 界面预览

![GREAT-PVT 启动器](docs/GREAT-PVT启动器界面.png)

## 注意

本仓库调用 GPL 引擎的方式是**命令行子进程**，属于独立程序协作，不构成 GPL 衍生作品；但**不得将引擎二进制打包进本仓库分发**，否则整个分发包须按 GPL 开源。

## 协议

MIT。详见 [LICENSE](LICENSE)。依赖关系见上文。
