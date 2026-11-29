# -*- coding: utf-8 -*-
# 大批量 PPP 批处理巡检脚本（供定时自动化调用）
# 用法：python -E -u _monitor.py
# 用环境变量 ROOT 指定工程根目录（默认当前目录），DRIVE 指定监测磁盘（默认根目录所在盘）。
import os, glob, csv, collections, shutil, subprocess, json, time

ROOT = os.environ.get('ROOT', os.path.abspath('.'))
DRIVE = os.environ.get('DRIVE', os.path.splitdrive(ROOT)[0] + os.sep)
OUT = os.path.join(ROOT, 'out')
STATE = os.path.join(ROOT, '_monitor_state.json')

# ---- 覆盖率 ----
fns = sorted(glob.glob(OUT + '/batch_*.csv'))
ok = set(); rows = 0; st = collections.Counter()
for f in fns:
    try:
        rs = list(csv.DictReader(open(f, encoding='utf-8-sig')))
    except BaseException:
        continue
    rows += len(rs)
    for r in rs:
        s = r.get('status') or r.get('状态') or ''
        st[s] += 1
        if s == 'OK':
            ok.add((r.get('station') or r.get('测站') or '').strip())
unique_ok = len(ok)
du = shutil.disk_usage(DRIVE)
free_gb = round(du.free / 1e9, 2)

# ---- 进程 ----
proc_out = ''
try:
    proc_out = subprocess.check_output(
        ['powershell', '-NoProfile', '-Command',
         "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
         "ForEach-Object { $_.CommandLine }"],
        text=True, stderr=subprocess.STDOUT)
except BaseException:
    proc_out = ''
lines = [l for l in proc_out.splitlines() if l.strip()]
master_alive = any('gx_run.py' in l for l in lines)
workers = sum(1 for l in lines if 'gx_worker.py' in l)

# ---- 完成 / 死亡判定 ----
summary_exists = os.path.exists(os.path.join(ROOT, 'summary.csv'))
report_exists = os.path.exists(os.path.join(ROOT, '实验总结报告.html'))

# ---- 进度停滞状态（跨次比对）----
state = {}
if os.path.exists(STATE):
    try:
        state = json.load(open(STATE, encoding='utf-8'))
    except BaseException:
        state = {}
prev_ok = state.get('last_ok', 0)
same_count = state.get('same_count', 0)
same_count = same_count + 1 if unique_ok == prev_ok else 0
state.update(last_ok=unique_ok, same_count=same_count, ts=time.time())
try:
    json.dump(state, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False)
except BaseException:
    pass

# ---- 综合状态 ----
if not master_alive:
    status = 'COMPLETE' if summary_exists else 'DEAD_NEED_RESTART'
elif master_alive and not summary_exists and (workers == 0 and same_count >= 2 or same_count >= 4):
    status = 'STALL_RISK'
else:
    status = 'ALIVE'

print('STATUS', status)
print('unique_OK_sites', unique_ok)
print('total_rows', rows)
print('states', dict(st))
print('D_free_GB', free_gb)
print('master_alive', master_alive, 'workers', workers)
print('summary_exists', summary_exists, 'report_exists', report_exists)
print('same_count', same_count)
