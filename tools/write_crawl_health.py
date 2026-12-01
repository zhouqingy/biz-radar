#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""write_crawl_health.py · 每天写一份「谁真的捞到东西」台账（只写 raw/crawl_health.json）

════════════════════════════════════════════════════════════════════════
为什么需要这个文件（2026-12-01 §5.133，用户授权「把沙箱补采状态做成每天可见」）
════════════════════════════════════════════════════════════════════════
查 12-01 那次「更新失败」时发现两件事：
  ① 闸门看到的 CRAWL_ADDED 是假的 0（已在 §5.132 修）；
  ② 沙箱代采其实**已经停了 6 天**（11-25 → 12-01 仓库里一条沙箱推送都没有），
     但任务状态一直显示 ACTIVE、last_run_at 天天更新 —— 只看任务状态是假绿。
第二个问题最要命：**触发 ≠ 执行**。调度器每天准点触发，执行轮里却没干成事，
而仓库这边看不出来（因为沙箱不推东西，CI 也照常跑，页面数字只前进一点点，
分不清是「今天真没新公告」还是「采集根本没跑」）。

所以每天写一份台账，把三个来源分开记：
  ci        = CI 这一轮采到多少（CRAWL_ADDED / 失败站数）
  sandbox   = 沙箱有没有往里补（raw 明细净增超出 CI 自身产出的部分）
  last_seen = 沙箱最后一次**真的有推送**是哪天（按 raw 文件 mtime 推不出来，
              所以用「与上一份台账相比 raw 净增 > 0」来滚动记录）

台账本身很小（约 30 行），跟数据一起提交，页面和邮件都能直接读，
不必再靠翻 Actions 日志才发现「沙箱又空跑了」。

输出契约（healthcheck.py 与页面都按这个读）：
  {
    "date": "2026-12-01",            # 本轮日期（北京）
    "ci": {"added": 5, "failed": 4, "rawAfter": 1823},
    "rawNet": 5,                      # raw 明细净增（含沙箱）
    "sandboxFresh": 0,                # 净增中超出的部分（沙箱贡献）
    "metaNew": 0, "metaAsOf": "...",
    "verdict": "ok|ci_blocked|stalled",
    "note": "人看的一句话",
    "lastSandbox": "2026-11-24",      # 沙箱最后一次真有推送的日期
    "daysSinceSandbox": 7,
    "hist": [{"d": "...", "ci": n, "sb": n, "v": "ok"}]   # 最近 14 天
  }

用法（CI 里调用，全部参数来自 GITHUB_ENV）：
  python3.11 write_crawl_health.py
"""
import json
import os
import sys
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'raw', 'crawl_health.json')
KEEP = 14


def _int(name, default=0):
    v = _env(name)
    try:
        return int(str(v).strip())
    except Exception:
        return default


def _env(name, default=''):
    """取环境变量；取不到就回落到 $GITHUB_ENV 文件里找。

    ★ 为什么需要这一步（2026-12-01 踩到）：同一步里前面那个 heredoc 用
      `python - <<PY >> "$GITHUB_ENV"` 把 META_* 写进了 GITHUB_ENV **文件**，
      但这些变量要等**下一步**才会被注入到环境里。本脚本和它在同一个 step、
      同一个 shell 里跑，所以 os.environ 里根本没有 META_ASOF（实测拿到 unknown）。
      直接读那个文件即可，不必等到下一步。
    """
    v = os.environ.get(name)
    if v not in (None, ''):
        return v
    p = os.environ.get('GITHUB_ENV')
    if p and os.path.isfile(p):
        try:
            for ln in open(p, encoding='utf-8', errors='ignore'):
                ln = ln.strip()
                if ln.startswith(name + '='):
                    return ln.split('=', 1)[1]
        except Exception:
            pass
    return default


def main():
    today = datetime.now(BJ).strftime('%Y-%m-%d')
    ci_add = _int('CRAWL_ADDED')
    ci_fail = _int('CRAWL_FAILED')
    raw_after = _int('RAW_AFTER')
    raw_net = _int('SANDBOX_FRESH')      # §5.132：实为 raw 明细净增（含沙箱+CI）
    meta_new = _int('META_NEW')
    meta_asof = _env('META_ASOF') or 'unknown'

    # 沙箱贡献的估算：净增超出 CI 自身日志合计的部分。
    # ⚠ 这是**估算不是精确值**：CI 自己采到的条数也可能没进 raw 明细（被清洗掉），
    #   沙箱补的也可能被 CI 的日志合计覆盖。所以字段叫 sandboxFresh 且台账里
    #   同时保留 rawNet 与 ci.added 原值，读的人能自己核。
    #   用它的场景只有一个：判断「今天池子有没有变大」——那个判据 rawNet 就够，
    #   sandboxFresh 只用于「沙箱到底有没有在干活」的长期观察。
    sb = raw_net - ci_add
    if sb < 0:
        sb = 0

    # ── 读旧台账，滚动维护 lastSandbox / hist ────────────────────────
    old = {}
    if os.path.isfile(OUT):
        try:
            old = json.load(open(OUT, encoding='utf-8'))
        except Exception:
            old = {}
    last_sb = old.get('lastSandbox') or ''
    if sb > 0:
        last_sb = today

    days_since = ''
    if last_sb:
        try:
            d0 = datetime.strptime(last_sb, '%Y-%m-%d').date()
            days_since = (datetime.strptime(today, '%Y-%m-%d').date() - d0).days
        except Exception:
            days_since = ''

    # ── 结论 ────────────────────────────────────────────────────────
    # ok       = 有进展（CI 或沙箱任一侧捞到东西）
    # ci_blocked = CI 被拒但沙箱补上了（B 方案认为数据有推进）
    # stalled  = 两边都空，且库内也没新增 → 真的停了
    if ci_fail >= 3 and ci_add == 0 and sb == 0 and meta_new == 0:
        verdict = 'stalled'
    elif ci_fail >= 3 and ci_add == 0:
        verdict = 'ci_blocked'
    else:
        verdict = 'ok'

    if verdict == 'stalled':
        note = ('采集实质失效：CI %d 站拒访、新增 0 条，沙箱今日也未补采，库内无新条目'
                % ci_fail)
        if days_since != '' and days_since >= 3:
            note += '；沙箱已连续 %d 天没有推送' % days_since
    elif verdict == 'ci_blocked':
        note = ('CI 侧 %d 站拒访（源站封 GHA IP），但沙箱今日补采 %d 条，数据有推进'
                % (ci_fail, sb))
    elif ci_add > 0 or sb > 0:
        note = '正常：CI 新增 %d 条%s' % (ci_add, ('，沙箱补采 %d 条' % sb) if sb else '')
    else:
        note = '站点全通、今日确无新公告（属正常静默）'

    hist = [h for h in (old.get('hist') or []) if isinstance(h, dict) and h.get('d') != today]
    hist.append({'d': today, 'ci': ci_add, 'sb': sb, 'v': verdict})
    hist = hist[-KEEP:]

    data = {
        'date': today,
        'ci': {'added': ci_add, 'failed': ci_fail, 'rawAfter': raw_after},
        'rawNet': raw_net,
        'sandboxFresh': sb,
        'metaNew': meta_new,
        'metaAsOf': meta_asof,
        'verdict': verdict,
        'note': note,
        'lastSandbox': last_sb,
        'daysSinceSandbox': days_since,
        'hist': hist,
    }
    # 人工种入的基线说明要保留：否则跑过一天就丢了，日后看文件会误以为
    # lastSandbox=2026-11-24 是脚本自己观测到的（其实是从仓库提交记录回填的）。
    if old.get('_seeded'):
        data['_seeded'] = old['_seeded']
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print('[采集台账] %s · %s' % (today, note))
    print('[采集台账] 已写入 %s（沙箱最后推送 %s，距今 %s 天）'
          % (OUT, last_sb or '无记录', days_since if days_since != '' else '?'))
    return 0


if __name__ == '__main__':
    sys.exit(main())
