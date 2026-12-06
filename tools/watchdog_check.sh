#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# 商机雷达·每日兜底看门狗（由 .github/workflows/watchdog.yml 调用）
#
# 分工：本文件只管「取数据 + 按判定行动」，判定逻辑在 watchdog_gate.py。
#   判定 OK:<n>      → 今天已成功，退出 0
#   判定 IN_PROGRESS → 有运行在跑，不补跑，退出 0
#   判定 NEED        → 发 repository_dispatch 补一次
#   判定 API_FAIL:*  → 状态读不到，不补跑，退出 1（workflow 变红，人看得见）
#
# ⚠ 2026-12-03 两次事故，别再犯：
#   ① 判定逻辑写在 YAML 的 run: | 里、用单引号包多行 python → YAML 扫描器
#      报 ScannerError，workflow 连 job 都建不出来。
#   ② 改用 heredoc 但把 290KB 的 JSON 塞进环境变量 → Argument list too long，
#      判定值变空，runner 上表现为 exit 127。
#   现在：JSON 走临时文件，逻辑走独立 .py，shell 只做流程。
# ══════════════════════════════════════════════════════════════════════
set -uo pipefail

REPO="${REPO:?REPO 未设置}"
GH_TOKEN="${GH_TOKEN:?GH_TOKEN 未设置}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

TODAY=$(TZ=Asia/Shanghai date +%Y-%m-%d)
echo "检查日期（北京）：$TODAY"

API="https://api.github.com/repos/$REPO"

RUNS_FILE=$(mktemp)
trap 'rm -f "$RUNS_FILE"' EXIT

# 用 --fail，让 HTTP 4xx/5xx 也能被识别（否则会写进一段错误 JSON）
CODE=$(curl -sS --max-time 30 -o "$RUNS_FILE" -w '%{http_code}' \
  -H "Authorization: Bearer $GH_TOKEN" \
  -H "Accept: application/vnd.github+json" \
  "$API/actions/workflows/daily.yml/runs?per_page=20" || echo "000")

SIZE=$(wc -c < "$RUNS_FILE" 2>/dev/null | tr -d ' ')
echo "取运行记录：HTTP $CODE，$SIZE 字节"

if [ "$CODE" != "200" ] || [ -z "$SIZE" ] || [ "$SIZE" -lt 10 ]; then
  echo "::warning::拉取运行记录失败（HTTP $CODE / $SIZE 字节），本轮不补跑"
  exit 1
fi

VERDICT=$(python3 "$HERE/watchdog_gate.py" "$RUNS_FILE")
GATE_RC=$?

echo "判定：${VERDICT:-<空>}（gate 退出码 $GATE_RC）"

case "$VERDICT" in
  OK:*)
    echo "今天已有成功运行（run ${VERDICT#OK:}），无需补跑"
    exit 0
    ;;
  IN_PROGRESS)
    echo "今天有运行正在进行中，不补跑（避免并发冲突）"
    exit 0
    ;;
  QUIET_HOURS:*)
    echo "静默时段（北京 ${VERDICT#QUIET_HOURS:}），不补跑"
    echo "  半夜补跑会连带触发发信（2026-12-07 §5.164：01:00 误发同事周报的成因）"
    exit 0
    ;;
  NEED)
    echo "今天还没有成功的 daily 运行，触发一次补跑"
    ;;
  *)
    echo "::warning::状态无法判定（${VERDICT:-<空>}），本轮不补跑，避免误触发"
    exit 1
    ;;
esac

# 补跑：用 repository_dispatch，与人工触发的路径完全一致。
# 不用 workflow_dispatch，因为那需要 actions:write。
DCODE=$(curl -sS --max-time 30 -o /dev/null -w '%{http_code}' -X POST \
  -H "Authorization: Bearer $GH_TOKEN" \
  -H "Accept: application/vnd.github+json" \
  "$API/dispatches" \
  -d '{"event_type":"manual-run"}')

echo "触发返回：HTTP $DCODE"
if [ "$DCODE" = "204" ]; then
  echo "已补触发。数据会在 daily 跑完后由它自己提交并推送。"
  exit 0
fi

echo "::error::补触发失败（HTTP $DCODE）"
exit 1
