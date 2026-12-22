#!/bin/sh
# تشغيل أمر داخل cgroup v1 بحصة CPU مماثلة لـ Render free (0.15 vCPU = 15ms/100ms).
# الاستخدام: sh tools/perf/run_cg.sh python tools/perf/bench_hotpath.py 400 90 30 serial A
CG=/sys/fs/cgroup/cpu/br7test
[ -d "$CG" ] || mkdir "$CG"
echo 100000 > "$CG/cpu.cfs_period_us"
echo 15000 > "$CG/cpu.cfs_quota_us"
echo $$ > "$CG/cgroup.procs"
exec "$@"
