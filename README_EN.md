# GNSS Automation Toolchain

> Chaining GREAT-PVT / Anubis / RTKLIB into an unattended batch-processing pipeline that can run hundreds of GNSS stations and resume after interruption.

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](great-pvt-batch/LICENSE)
[![Python](https://img.shields.io/badge/Python-3.8%2B-blue.svg)](https://www.python.org/)
[![Chinese](https://img.shields.io/badge/%E4%B8%AD%E6%96%87-Chinese-red.svg)](README.md)

> Full user guide: [USAGE_EN.html](USAGE_EN.html) (self-contained single page, open directly in a browser) / [Chinese guide](USAGE.html)
>
> Download-channel findings (2026-12-07): [FINDINGS_20261207_EN.html](FINDINGS_20261207_EN.html) / [Chinese](FINDINGS_20261207.html) - measured results and working options for CDDIS / Wuhan IGS / GitHub download paths.

## What is this?

In GNSS precise point positioning (PPP) or data-quality analysis, a single experiment often means processing hundreds of stations over dozens of days, comparing accuracy across constellation combinations - downloading, editing configs, running solutions, checking quality and plotting, all by hand. Slow, error-prone, and starting from scratch whenever a run breaks.

This toolchain solves exactly that:

- Who it's for: researchers and graduate students working on GNSS PPP, multi-constellation positioning, and observation-data quality analysis.
- What it solves: automates the whole flow "download data -> batch solve -> quality control -> plot results", with checkpoint resume.
- How: scheduling, parsing, downloading, plotting and GUIs are all self-developed; the solving core uses mature open-source engines invoked as command-line child processes.

In one line: it is not a new positioning algorithm, but an engineering toolchain that assembles existing engines into something that runs large batch experiments unattended.

## The three subprojects

| Subproject | Role | Engine dependency |
|---|---|---|
| [gnss-data-tools](gnss-data-tools/) | Data acquisition & general algorithms: multi-source download, elevation/azimuth, pure-Python SPP, plotting | None (fully self-developed) |
| [anubis-batch-qc](anubis-batch-qc/) | Anubis QC automation: batch scheduling, report parsing, quality grading, GUI | Anubis (GPL) |
| [great-pvt-batch](great-pvt-batch/) | Processing pipeline: controller/worker, checkpoint resume, solving GUI, result analysis | GREAT-PVT, RTKLIB |

## Architecture

```
Data acquisition & algorithms   gnss-data-tools    <- self-developed, usable by anyone
        |
        +-- Quality control     anubis-batch-qc    --calls--> Anubis.exe
        |
        +-- Processing scheduler great-pvt-batch   --calls--> GREAT-PVT / RTKLIB
```

All three layers share the download and algorithm modules in `gnss-data-tools`. Upper layers invoke GPL engines as command-line child processes - independent program collaboration, **not a GPL derivative work**.

## Key capabilities

- Unattended batch PPP solving over multiple stations, days and 15 constellation combinations
- Checkpoint resume (unique key + persisted state), atomic writes, disk-space guard
- Anubis batch QC: completeness / cycle-slip / multipath grading, self-contained HTML reports
- Multi-source download: BKG / Wuhan University IGS / NASA CDDIS redundancy, automatic Hatanaka decompression
- Pure-Python SPP engine and satellite elevation/azimuth computation (zero external engine dependency)

## License & compliance

**Self-developed code is MIT** (see each subdirectory's `LICENSE`): free to use, modify and use commercially, provided copyright and license notices are kept.

**No third-party engines are bundled.** GREAT-PVT (GPLv3), G-Nut/Anubis (GPL) and RTKLIB (GPL-family) must be obtained from their official channels. This repository only invokes them as command-line child processes - it does not link, modify or bundle their code, so it is **not a GPL derivative work** and the MIT parts keep their own license. If you redistribute an engine together with these tools in one package, that part must follow the engine's license.

**No data or credentials**: no observation data, SP3 products or `earthdata.txt`-style files are included (they are listed in `.gitignore`); CDDIS accounts are read from environment variables.

## Configuration

Requires Python 3.8+. Core scheduling, downloading and parsing use only the standard library; plotting scripts additionally need `matplotlib` (`pip install -r requirements.txt`).

Each subproject runs relative to its script directory by default, with no hardcoded drive letters. To point at your own project directories, override with environment variables (`GNSS_BASE`, `GNSS_PVT_PKG`, `GNSS_ANUBIS_PKG`, `ANUBIS_EXE`, etc. - full table in [USAGE_EN.html#env](USAGE_EN.html#env)). A few historical defaults remain in `gx_run.py` / `gx_worker.py` (sample station `BJFS_2025080`, year 2025 / DOY 80); override them with `GNSS_SAMPLE` / `GNSS_YEAR` / `GNSS_DOY`.

## Contact & feedback

- Issues: ask questions or report problems publicly on the Issues page.
- Discussions: post like a forum on the Discussions page (enabled).
