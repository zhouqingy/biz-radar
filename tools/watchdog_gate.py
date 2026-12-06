#!/usr/bin/env python3
# ══════════════════════════════════════════════════════════════════════
# 看门狗判定：今天（北京）有没有一次成功的 daily 运行？
#
# 用法：python3 watchdog_gate.py <runs.json>
#   输出（唯一一行）：
#     OK:<run_number>  今天已有 success
#     IN_PROGRESS      今天有运行在跑，不补跑
#     NEED             今天没记录 / 全失败 → 需要补一次
#     API_FAIL:<原因>  读不到状态 → 不补跑（避免 API 抖动变连环触发）
#
# 退出码：0 = 判定得出；1 = API_FAIL
#
# 2026-12-03 两次事故留痕：
#   ① 判定逻辑写在 YAML 的 run: | 块里用单引号包多行 python →
#      YAML ScannerError，job 根本建不出来（jobs total_count = 0）。
#   ② 改成 heredoc 后，20 条运行的完整 JSON 有 290KB，塞进环境变量
#      触发 "Argument list too long" → VERDICT 为空 → 兜底分支 exit 1；
#      在 runner 上还表现为 exit 127。
#   现在：JSON 走文件参数，逻辑走独立文件，shell 里只剩判断和 curl。
# ══════════════════════════════════════════════════════════════════════
import json
import os
import sys
from datetime import datetime, timedelta, timezone


def main(argv):
    if len(argv) < 2:
        print("API_FAIL:no input file")
        return 1

    bj = timezone(timedelta(hours=8))
    # 测试钩子：WATCHDOG_NOW=2026-12-07T00:20:00+08:00 可模拟任意时刻（生产不设）
    _ov = (os.environ.get("WATCHDOG_NOW") or "").strip()
    now = datetime.fromisoformat(_ov) if _ov else datetime.now(bj)
    if now.tzinfo is None:
        now = now.replace(tzinfo=bj)
    today = now.date().isoformat()

    # ── 静默时段（2026-12-07 事故 §5.164）─────────────────────────────
    # 看门狗按「北京自然日」判定，跨零点就认为「今天还没跑」→ 立刻补跑。
    # 12-07 00:20 就是这样跑起来的，补跑完连带把日报/周报发到凌晨 01:00。
    # 采集本身在半夜跑没有意义（上游也不发标），所以 06:30 前、21:00 后一律不补。
    if now.hour < 6 or (now.hour == 6 and now.minute < 30) or now.hour >= 21:
        print("QUIET_HOURS:" + now.strftime("%H:%M"))
        return 0

    try:
        with open(argv[1], encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        print("API_FAIL:json")
        return 1

    runs = d.get("workflow_runs") or []
    # 拿不到任何记录时不敢补跑：API 抖动会变成连环触发
    if not runs:
        msg = str(d.get("message") or "no runs returned")[:60]
        print("API_FAIL:" + msg.replace("\n", " "))
        return 1

    today_runs = []
    for r in runs:
        ca = r.get("created_at") or ""
        if not ca:
            continue
        try:
            dt = datetime.strptime(ca, "%Y-%m-%dT%H:%M:%SZ")
            dt = dt.replace(tzinfo=timezone.utc).astimezone(bj)
        except Exception:
            continue
        if dt.date().isoformat() == today:
            today_runs.append(r)

    if not today_runs:
        print("NEED")
        return 0

    for r in today_runs:
        if r.get("status") == "in_progress":
            print("IN_PROGRESS")
            return 0

    for r in today_runs:
        if r.get("conclusion") == "success":
            print("OK:" + str(r.get("run_number")))
            return 0

    print("NEED")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
