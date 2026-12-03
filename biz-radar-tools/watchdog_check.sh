#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# 商机雷达·每日兜底看门狗（由 .github/workflows/watchdog.yml 调用）
#
# 判定：今天（北京）有没有一次 status=success 的 daily 运行？
#   OK:<run_number>  → 有，直接退出 0
#   IN_PROGRESS      → 有运行在跑，不补跑，退出 0
#   NEED             → 今天没记录 / 全失败 → 发 repository_dispatch 补一次
#   API_FAIL:*       → 状态读不到，**不补跑**（避免 API 抖动变成连环触发），退出 1
#
# 三次都 NEED 还补不成，workflow 会红，人能看见。
# 2026-12-03：原先把 python 直接嵌在 YAML 的 run: | 里，YAML 扫描器炸了，
#   workflow 两次运行都建不出 job。逻辑因此挪到这个文件。
# ══════════════════════════════════════════════════════════════════════
set -uo pipefail

REPO="${REPO:?REPO 未设置}"
GH_TOKEN="${GH_TOKEN:?GH_TOKEN 未设置}"

TODAY=$(TZ=Asia/Shanghai date +%Y-%m-%d)
echo "检查日期（北京）：$TODAY"

API="https://api.github.com/repos/$REPO"

RUNS_FILE=$(mktemp)
trap 'rm -f "$RUNS_FILE"' EXIT

# ⚠ 不要把 JSON 塞进环境变量传给 python：
#   20 条运行的完整 JSON（每条带几十个 *_url 字段）有几十 KB，
#   2026-12-03 实测直接把 runner 撑到 "Argument list too long"，
#   VERDICT 变空 → 走到兜底分支 exit 1。改用临时文件传参。
curl -sS --max-time 30 \
  -H "Authorization: Bearer $GH_TOKEN" \
  -H "Accept: application/vnd.github+json" \
  "$API/actions/workflows/daily.yml/runs?per_page=20" \
  -o "$RUNS_FILE" || echo '{}' > "$RUNS_FILE"

if [ ! -s "$RUNS_FILE" ]; then
  echo '{}' > "$RUNS_FILE"
fi
echo "运行记录字节数：$(wc -c < "$RUNS_FILE")"

VERDICT=$(RUNS_FILE="$RUNS_FILE" python3 - <<'PY'
import json, os
from datetime import datetime, timedelta, timezone

bj = timezone(timedelta(hours=8))
today = datetime.now(bj).date().isoformat()

try:
    with open(os.environ["RUNS_FILE"], encoding="utf-8") as f:
        d = json.load(f)
except Exception:
    print("API_FAIL:json")
    raise SystemExit

runs = d.get("workflow_runs") or []
# 拿不到任何记录时不敢补跑：API 抖动会变成连环触发
if not runs:
    msg = str(d.get("message") or "no runs returned")[:60]
    print("API_FAIL:" + msg.replace("\n", " "))
    raise SystemExit

today_runs = []
for r in runs:
    ca = r.get("created_at") or ""
    if not ca:
        continue
    try:
        dt = datetime.strptime(ca, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(bj)
    except Exception:
        continue
    if dt.date().isoformat() == today:
        today_runs.append(r)

if not today_runs:
    print("NEED")
    raise SystemExit

for r in today_runs:
    if r.get("status") == "in_progress":
        print("IN_PROGRESS")
        raise SystemExit

for r in today_runs:
    if r.get("conclusion") == "success":
        print("OK:" + str(r.get("run_number")))
        raise SystemExit

print("NEED")
PY
)

echo "判定：$VERDICT"

case "$VERDICT" in
  OK:*)
    echo "今天已有成功运行（run ${VERDICT#OK:}），无需补跑"
    exit 0
    ;;
  IN_PROGRESS)
    echo "今天有运行正在进行中，不补跑（避免并发冲突）"
    exit 0
    ;;
  NEED)
    echo "今天还没有成功的 daily 运行，触发一次补跑"
    ;;
  *)
    echo "::warning::状态无法判定（$VERDICT），本轮不补跑，避免误触发"
    exit 1
    ;;
esac

# 补跑：用 repository_dispatch，与人工触发的路径完全一致。
# 不用 workflow_dispatch，因为那需要 actions:write。
CODE=$(curl -sS --max-time 30 -o /dev/null -w '%{http_code}' -X POST \
  -H "Authorization: Bearer $GH_TOKEN" \
  -H "Accept: application/vnd.github+json" \
  "$API/dispatches" \
  -d '{"event_type":"manual-run"}')

echo "触发返回：HTTP $CODE"
if [ "$CODE" = "204" ]; then
  echo "已补触发。数据会在 daily 跑完后由它自己提交并推送。"
  exit 0
fi

echo "::error::补触发失败（HTTP $CODE）"
exit 1
