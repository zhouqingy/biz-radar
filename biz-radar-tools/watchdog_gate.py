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
import sys
from datetime import datetime, timedelta, timezone


def main(argv):
    if len(argv) < 2:
        print("API_FAIL:no input file")
        return 1

    bj = timezone(timedelta(hours=8))
    today = datetime.now(bj).date().isoformat()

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
