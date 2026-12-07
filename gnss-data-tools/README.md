# GNSS Data Tools

> 做实验第一步总是「把数据弄到手、把几何算清楚」——这个仓库就是干这两件事的。

GNSS 数据获取与通用算法小工具集。全部为自研 Python，仅依赖标准库（绘图脚本可选 matplotlib），**不含任何第三方 GNSS 引擎**，零授权包袱。

## 包含什么

| 文件 | 作用 |
|---|---|
| `data_fetch.py` | 数据下载统一调度：按测站/年/年积日检索观测与星历，选镜像、Hatanaka 解压、按命名规则归位 |
| `数据获取助手.py` | 上面下载流程的图形界面；支持在线检索 + 批量下载 |
| `whu_mirror.py` | 武汉大学 IGS 国内镜像下载模块，绕开 BKG 对广播星历的限流，失败回退法国 IGN |
| `cddis_mirror.py` | NASA CDDIS 下载模块（Earthdata OAuth），覆盖最全的兜底数据源 |
| `sat_azel.py` | 卫星高度角/方位角计算：SP3 拉格朗日插值、广播星历开普勒轨道、GLONASS RK4 积分，可导出 CSV 与天空图 |
| `pyrtk_gnss.py` | 纯 Python 单点定位（SPP）引擎，参照 RTKLIB rnx2rtkp 与 GPS ICD 自研，零第三方依赖 |
| `pyrtk_spp_run.py` | `pyrtk_gnss.spp` 的命令行封装，输出 RTKLIB 同格式 `.pos` |
| `plot_enu_scatter.py` | ENU 位置误差散点时序图（rtkplot 风格） |
| `fix_gps_igs_xml.py` | 批量补齐老旧 GREAT-PPP 的 GPS_IGS 配置缺失段 |

## 快速开始

```bash
python sat_azel.py --demo                      # 高度角计算演示
python pyrtk_spp_run.py --help                 # 纯 Python 单点定位
python 数据获取助手.py                          # 打开下载 GUI
```

无需安装第三方引擎。绘图脚本需要 `pip install matplotlib`。

## CDDIS 凭据

`cddis_mirror.py` 从环境变量 `CDDIS_USER` / `CDDIS_PASS` 读取 NASA Earthdata 账号；也可把账号密码分两行写入 `earthdata.txt`（可用 `CDDIS_CRED_FILE` 指定路径）。**凭据文件已加入 .gitignore，切勿提交。**

## 数据来源

观测/星历来自 BKG、武汉大学 IGS 中心、NASA CDDIS 等公开归档，使用时请遵守各数据源的条款。

## 协议

PolyForm Noncommercial 1.0.0——**允许非商业使用，禁止商业使用与售卖**。详见 [LICENSE](LICENSE)。
