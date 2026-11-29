# -*- coding: utf-8 -*-
"""
gx_recover.py —— 数据补齐（不受 gx_run.py 的 give_up bug 影响）

背景：gx_run.py 的放弃逻辑按「DL_FAIL 行数」而非「整站尝试次数」计数，
导致一站 15 个组合全下载失败时，一次就被判「放弃」、永不再试，于是有
49 个站在限流窗口里被提前放弃、整站缺失。本脚本绕开 gx_run，自行管理
「整站级重试 + 冷却」，把缺失站补齐。

补齐对象（来自 _recover_list.json）：
  * no_real      ：整站缺失（只有空配置 DL_FAIL 残行），必须补齐
  * has_no_result：有 NO_RESULT 组合（下载成功但 PPP 失败），重跑可能救回

流程：
  1) 并行跑 todo 站（每站走完整 gx_worker：下载→全部组合PPP→QC）；
  2) 成功的站标记 done，失败的站整站重试（至多 MAX_PER_STATION 次）；
  3) 每趟之间冷却 COOLDOWN，扛 BKG 限流窗口；
  4) 全部补齐后，把「所有 batch_*.csv + recover_out.csv」合并去重
     （丢弃空配置残行），写出干净的 summary.csv；
  5) 链式调用 analyze_multisys.py + gen_docs.py 出最终论文/开题。

用法: python gx_recover.py
"""
import os
import sys
import csv
import json
import time
import glob
import shutil
import subprocess

import gx_run as G

BASE = G.BASE
OUT = G.OUT
LOG = os.path.join(BASE, "recover.log")
RECOVER_OUT = os.path.join(OUT, "recover_out.csv")
PRIO = {"OK": 2, "NO_RESULT": 1, "DL_FAIL": 0}


def log(s):
    line = "[{}] {}".format(time.strftime("%m-%d %H:%M:%S"), s)
    print(line, flush=True)
    try:
        open(LOG, "a", encoding="utf-8").write(line + "\n")
    except BaseException:
        pass


def run_stations(lst, workers=14):
    """并行跑一批站，返回 {site: rows_of(result.json)}"""
    running = {}
    pending = list(lst)
    collected = {}

    def launch(s):
        p = subprocess.Popen(
            [G.PY, "-u", G.WORKER, s, "2025", "80", bdir],
            env=G.clean_env(), stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, creationflags=0x08000000)
        running[p] = s

    t0 = time.time()
    while pending or running:
        while pending and len(running) < workers:
            if G.free_gb() < 3.0:
                log("⚠ 磁盘余量不足 3GB，暂停派活 60s")
                time.sleep(60)
                continue
            s = pending.pop(0)
            launch(s)
            time.sleep(0.3)
        if not running:
            break
        done_ps = [p for p in list(running) if p.poll() is not None]
        for p in done_ps:
            s = running.pop(p)
            rj = os.path.join(bdir, s, "result.json")
            try:
                rec = json.load(open(rj, encoding="utf-8"))
                collected[s] = G.rows_of(rec)
            except BaseException:
                collected[s] = []
            shutil.rmtree(os.path.join(bdir, s), ignore_errors=True)
        if not done_ps:
            time.sleep(1.5)
    for p in list(running):
        try:
            p.wait(timeout=600)
        except BaseException:
            p.kill()
        s = running.pop(p, None)
        rj = os.path.join(bdir, s, "result.json")
        try:
            rec = json.load(open(rj, encoding="utf-8"))
            collected[s] = G.rows_of(rec)
        except BaseException:
            collected[s] = []
        shutil.rmtree(os.path.join(bdir, s), ignore_errors=True)
    log("  本趟 {} 站 耗时 {:.1f}min".format(len(lst), (time.time() - t0) / 60))
    return collected


def dedup_best(rows):
    best = {}
    for r in rows:
        st = r.get("状态") or ""
        k = (r.get("测站"), r.get("配置"))
        cur = best.get(k)
        if cur is None or PRIO.get(st, -1) > PRIO.get(cur.get("状态"), -1):
            best[k] = r
    return list(best.values())


def build_clean_summary():
    rows = []
    files = sorted(glob.glob(os.path.join(OUT, "batch_*.csv")))
    files = [f for f in files if os.path.isfile(f)]
    if os.path.isfile(RECOVER_OUT):
        files.append(RECOVER_OUT)
    for f in files:
        with open(f, encoding="utf-8-sig", newline="") as fh:
            rows += [r for r in csv.DictReader(fh)
                     if (r.get("配置") or "").strip()]   # 丢弃空配置残行
    flat = dedup_best(rows)
    keys = []
    for r in flat:
        for k in r.keys():
            if k not in keys:
                keys.append(k)
    sp = os.path.join(BASE, "summary.csv")
    with open(sp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        w.writerows(flat)
    n_sta = len(set(r.get("测站") for r in flat))
    log("干净汇总 {} 行（{} 站）-> {}".format(len(flat), n_sta, sp))
    return sp


def main():
    info = json.load(open(os.path.join(BASE, "_recover_list.json"),
                          encoding="utf-8"))
    missing = set(info.get("no_real") or [])
    nores = set(info.get("has_no_result") or [])
    todo = sorted(missing | nores)
    log("=" * 58)
    log("补齐目标：整站缺失 {} + NO_RESULT {} = {} 站".format(
        len(missing), len(nores), len(todo)))

    attempts = {s: 0 for s in todo}
    MAX_PER_STATION = 8
    MAX_PASSES = 10
    COOLDOWN = 40 * 60
    workers = 14

    global bdir
    bdir = os.path.join(OUT, "recover_batch")
    os.makedirs(bdir, exist_ok=True)

    # 断点续跑：若上次已产出部分 recover_out，先加载进来
    new_rows = []
    done = set()
    if os.path.isfile(RECOVER_OUT):
        with open(RECOVER_OUT, encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                new_rows.append(r)
                done.add(r.get("测站"))
        log("续跑：已从 recover_out 载入 {} 站已完成".format(len(done)))

    for pidx in range(MAX_PASSES):
        pending = [s for s in todo if s not in done and attempts[s] < MAX_PER_STATION]
        if not pending:
            log("所有目标站均已补齐或达到重试上限")
            break
        log("-" * 58)
        log("第 {} 趟：待跑 {} 站（已补 {} 站）".format(
            pidx + 1, len(pending), len(done)))
        collected = run_stations(pending, workers)
        for s in pending:
            rows = collected.get(s) or []
            real = [r for r in rows if (r.get("配置") or "").strip()]
            if real:
                new_rows.extend(rows)
                done.add(s)
                log("  ✓ {} 补齐成功（{} 组合）".format(s, len(real)))
            else:
                attempts[s] += 1
                log("  ✗ {} 仍失败（第{}次，剩{}次）".format(
                    s, attempts[s], MAX_PER_STATION - attempts[s]))
        if done >= set(todo):
            log("全部补齐完成")
            break
        remaining = [s for s in todo if s not in done]
        if remaining and pidx < MAX_PASSES - 1:
            log("限流中，冷却 {} 分钟后继续（剩 {} 站）".format(
                COOLDOWN // 60, len(remaining)))
            time.sleep(COOLDOWN)

    # 写出本趟补齐结果
    flat_new = dedup_best(new_rows)
    keys = []
    for r in flat_new:
        for k in r.keys():
            if k not in keys:
                keys.append(k)
    with open(RECOVER_OUT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        w.writerows(flat_new)
    log("补齐产出 {} 行 -> {}".format(len(flat_new), RECOVER_OUT))

    # 合并出干净汇总
    build_clean_summary()

    # 链式：分析 + 出论文
    log("-" * 58)
    log("开始分析 + 出论文")
    for step in ("analyze_multisys.py", "gen_docs.py"):
        log(">>> python {}".format(step))
        rc = subprocess.run(
            [G.PY, step], cwd=BASE, env=G.clean_env()).returncode
        log("<<< {} rc={}".format(step, rc))

    log("=" * 58)
    log("补齐流程结束")


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit as e:
        code = e.code or 0
    except BaseException as e:
        log("RECOVER_FATAL " + str(e)[:200])
        code = 1
    sys.exit(code)
