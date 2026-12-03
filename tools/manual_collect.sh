#!/bin/bash
# ════════════════════════════════════════════════════════════════════
# 商机雷达 · 手动补采工具（沙箱侧）
#
# 2026-12-03 §5.159 用户拍板：沙箱定时任务（crontab）降级为手动。
# 原因：沙箱会休眠，cron 触发时机器不在线 = 静默漏跑，比没有更危险。
#       自动采集/发信已全部交给 GitHub Actions（daily.yml / mail.yml）。
#       本脚本只保留「人想补一次」时的完整链路，默认不推送、不发信。
#
# 用法：
#   bash manual_collect.sh                    # 采集+构建+体检（不推送、不发信）
#   bash manual_collect.sh --push             # 追加：推送 data*.js 上线
#   bash manual_collect.sh --sites 浙江,合肥 --days 3
#   bash manual_collect.sh --dry-run          # 只打印将执行的命令
#
# 红线：不碰 biz_rules.py / semantic_drop / 12 条删除规则 / AMT_FOCUS_MIN_YI；
#       推送前必须确认远端没有 in_progress 的 Actions 运行（§5.151）。
# ════════════════════════════════════════════════════════════════════
set -uo pipefail
cd "$(dirname "$0")" || exit 1

PY=python3.11
SITES="江苏,浙江,合肥,安庆,常州,苏州"
DAYS=3
DO_PUSH=0
DRY=0
LOG="raw/manual_collect.log"
mkdir -p raw
touch "$LOG"
log() { echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --push) DO_PUSH=1 ;;
    --dry-run) DRY=1 ;;
    --sites) SITES="$2"; shift ;;
    --days) DAYS="$2"; shift ;;
    *) echo "未知参数：$1"; exit 2 ;;
  esac
  shift
done

run() {
  if [ "$DRY" = "1" ]; then echo "  [dry] $*"; else "$@"; fi
}

log "=== 手动补采开始 sites=$SITES days=$DAYS push=$DO_PUSH dry=$DRY ==="

# 0) 开工必读校验（不通过直接退出，避免口径漂移）
if [ "$DRY" = "0" ]; then
  $PY preflight.py >/dev/null 2>&1 || { log "❌ preflight 未通过，终止"; exit 3; }
  log "preflight 通过"
fi

# 1) 采集（只跑标讯主链路，不动邮件）
run $PY collect_v4.py --sites "$SITES" --days "$DAYS" --merge --allow-degraded || log "⚠ 采集有失败，继续"
run $PY oversea_sources.py || log "⚠ 海外源失败，继续"

# 2) 全量重建（build_data 内含 semantic_drop 硬过滤 / judge 判定 / hist）
run $PY build_data.py || { log "❌ build_data 失败，终止"; exit 4; }
run $PY build_web.py || { log "❌ build_web 失败，终止"; exit 5; }

# 3) 体检（--no-sync：不自动改 index.html，避免污染线上正本）
run $PY healthcheck.py --no-sync || log "⚠ 体检有问题，请看报告"

# 4) 推送（显式 --push 才做）
if [ "$DO_PUSH" = "1" ]; then
  if [ "$DRY" = "0" ]; then
    # §5.151：远端有 in_progress 运行一律不推，避免撞车
    BUSY=$($PY - <<'PYEOF'
import json, urllib.request
tok = open('/root/.config/bizradar/gh_token').read().strip()
req = urllib.request.Request('https://api.github.com/repos/zhouqingy/biz-radar/actions/runs?per_page=10',
                             headers={'Authorization': 'Bearer ' + tok})
try:
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.load(r)
    print(sum(1 for x in d.get('workflow_runs', []) if x.get('status') == 'in_progress'))
except Exception:
    print(99)   # 查不到就当作忙，宁可不推
PYEOF
)
    if [ "$BUSY" != "0" ]; then
      log "⛔ 远端有 $BUSY 个 in_progress 运行，本次不推送（等它跑完再执行 --push）"
      exit 6
    fi
  fi
  run $PY gh_push_many.py "手动补采 $(date -u '+%Y-%m-%d %H:%M') UTC" \
    ../biz-radar/data.items.js:data.items.js \
    ../biz-radar/data.chunk-lead.js:data.chunk-lead.js \
    ../biz-radar/data.chunk-rest.js:data.chunk-rest.js \
    ../biz-radar/data.core.js:data.core.js \
    ../biz-radar/data.changes.js:data.changes.js \
    ../biz-radar/data.news.js:data.news.js || { log "❌ 推送失败"; exit 7; }
  log "推送完成"
else
  log "未加 --push：数据只落本地，不推线上"
fi

log "=== 手动补采结束 ==="
log "提示：邮件不在这里发。需要发信走 CI（mail.yml）或 $PY send_daily.py --dry-run 先看闸门"
