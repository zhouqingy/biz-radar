#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selfcheck_report.py · 过滤自检 + 数据血缘报告（F30 / F29）

目的：用**同一份规则源**（biz_rules.semantic_drop / judge）反向核对现有 ① 库，
回答三个一直被追问的问题：
  1. 库里这些数是哪来的（平台 / 抓取日 / 分档）
  2. 现有库存量里还有没有「按今天的规则不该留」的漏网项
  3. 字段缺多少、链接坏多少、金额档怎么分布

⚠ 只读，不删不改任何数据、不改页面。发现的疑似漏网项只列清单，不自动执行。
⚠ 口径一律调 biz_rules，本脚本不另写任何关键词。
用法：python3.11 biz-radar-tools/selfcheck_report.py [--out 数据自检报告.html]
"""
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SITE = os.environ.get('BIZ_SITE', os.path.join(ROOT, 'biz-radar'))
sys.path.insert(0, HERE)

import preflight  # noqa: E402,F401  （开工必读校验，导入即执行）
import biz_rules as BR  # noqa: E402

FILES = ['data.items.js', 'data.chunk-lead.js', 'data.chunk-rest.js']
COLS = ['id', 't', 'st', 'g', 'sg', 'sG', 'sR', 'hm', 'ind', 'rg', 'city', 'buyer',
        'win', 'amt', 'd', 'dl', 'p', 'url', 'mode', 'snip', 'sc', 'bk', 'w', 'iv', 'dp', 'linkbad']


def load(name):
    p = os.path.join(SITE, name)
    t = open(p, encoding='utf-8').read()
    m = re.search(r'=\s*(\{.*\})\s*;?\s*$', t, re.S)
    return json.loads(m.group(1))


def rows():
    out = []
    for f in FILES:
        d = load(f)
        cols = d.get('cols', {})
        n = d.get('n') or 0
        # ⚠ order 是「全局行号」，不是 cols 数组下标；cols 按分片内顺序 0..n-1 排列。
        #   2026-12-03 踩过：拿 order 当 index 取 cols，win 覆盖率只剩 3.3%（应为 ~20%）。
        for i in range(n):
            r = {}
            for c in COLS:
                v = cols.get(c)
                r[c] = v[i] if isinstance(v, list) and i < len(v) else ''
            r['_src'] = f.replace('data.', '').replace('.js', '')
            r['_row'] = (d.get('order') or [])[i] if i < len(d.get('order') or []) else i
            out.append(r)
    return out


def pct(a, b):
    return f'{a / b * 100:.1f}%' if b else '—'


def main():
    rs = rows()
    total = len(rs)

    # ── 1. 分档 / 分层 / 地区 ──────────────────────────────────
    by_src = Counter(r['_src'] for r in rs)
    by_g = Counter(r['g'] or '?' for r in rs)
    by_ind = Counter(r['ind'] or '未标' for r in rs)
    by_rg = Counter(r['rg'] or '未标' for r in rs)
    by_mode = Counter(r['mode'] or '未识别' for r in rs)

    # ── 2. 字段完整度 ────────────────────────────────────────
    fields = ['win', 'amt', 'buyer', 'd', 'url', 'mode', 'snip', 'dl']
    fill = {f: sum(1 for r in rs if str(r.get(f, '')).strip() not in ('', '0', 'None')) for f in fields}

    # ── 3. 质量标记 ─────────────────────────────────────────
    linkbad = sum(1 for r in rs if str(r.get('linkbad', '0')) == '1')
    iv0 = sum(1 for r in rs if str(r.get('iv', '1')) == '0')
    w1 = sum(1 for r in rs if str(r.get('w', '0')) == '1')
    amt_ge1 = sum(1 for r in rs if isinstance(r.get('amt'), (int, float)) and r['amt'] >= BR.AMT_FOCUS_MIN_YI)
    amt_lt1 = sum(1 for r in rs if isinstance(r.get('amt'), (int, float)) and 0 < r['amt'] < BR.AMT_FOCUS_MIN_YI)
    amt_none = total - amt_ge1 - amt_lt1

    # ── 4. 用现行规则反查：会不会被判删 ──────────────────
    sem_hits = []       # 存量里按现规则应删（疑似漏网）
    judge_iv0 = []      # judge 判不可投
    seg_counter = Counter()
    for r in rs:
        t = str(r.get('t') or '')
        drop, code, why = BR.semantic_drop(t)
        if drop:
            sem_hits.append({'id': r['id'], 't': t, 'code': code, 'why': why,
                             'd': r.get('d', ''), 'g': r.get('g', ''), 'p': r.get('p', '')})
        try:
            j = BR.judge(t, str(r.get('snip') or ''), r.get('amt') if isinstance(r.get('amt'), (int, float)) else None,
                         str(r.get('st') or ''), str(r.get('buyer') or ''), str(r.get('win') or ''),
                         str(r.get('bk') or ''))
            seg_counter[j.get('segname') or '其他'] += 1
            if not j.get('investable', True):
                judge_iv0.append({'id': r['id'], 't': t, 'drop': j.get('drop', ''), 'd': r.get('d', '')})
        except Exception as e:      # 单条异常不中断全表
            judge_iv0.append({'id': r['id'], 't': t, 'drop': 'ERR:' + str(e)[:60], 'd': r.get('d', '')})

    sem_by_code = Counter(x['code'] for x in sem_hits)

    # ── 5. 数据血统：平台分布 / 最近日期 ──────────────────────
    by_p = Counter(str(r.get('p') or '未标') for r in rs)
    dates = sorted(str(r.get('d')) for r in rs if re.match(r'^\d{4}-\d{2}-\d{2}$', str(r.get('d') or '')))
    d_min, d_max = (dates[0], dates[-1]) if dates else ('—', '—')

    R = {
        'generated': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'total': total,
        'by_src': dict(by_src),
        'by_g': dict(by_g),
        'by_ind': dict(by_ind.most_common()),
        'by_rg': dict(by_rg.most_common()),
        'by_mode': dict(by_mode.most_common()),
        'fill': fill,
        'linkbad': linkbad,
        'iv0': iv0,
        'w1': w1,
        'amt_ge1': amt_ge1,
        'amt_lt1': amt_lt1,
        'amt_none': amt_none,
        'sem_total': len(sem_hits),
        'sem_by_code': dict(sem_by_code),
        'sem_list': sem_hits[:200],
        'judge_iv0_total': len(judge_iv0),
        'judge_iv0_list': judge_iv0[:100],
        'seg': dict(seg_counter.most_common()),
        'by_p': dict(by_p.most_common(20)),
        'date_range': [d_min, d_max],
    }

    out_json = os.path.join(ROOT, '数据自检报告.json')
    json.dump(R, open(out_json, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    # ── 6. 输出 HTML ────────────────────────────────────────
    def bar(dic, total_n, color='#2563eb'):
        h = []
        for k, v in list(dic.items())[:14]:
            w = v / total_n * 100 if total_n else 0
            h.append(f'<div class="row"><span class="k">{k}</span>'
                     f'<span class="bar"><i style="width:{w:.1f}%;background:{color}"></i></span>'
                     f'<span class="v">{v} · {pct(v, total_n)}</span></div>')
        return ''.join(h)

    sem_rows = ''.join(
        f'<tr><td>{x["code"]}</td><td class="t">{x["t"][:60]}</td><td>{x["d"]}</td><td>{x["g"]}</td></tr>'
        for x in sem_hits[:60]) or '<tr><td colspan="4" class="ok">无</td></tr>'

    html = f'''<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>数据自检报告 · {R["generated"]}</title>
<style>
:root{{--bg:#f6f7f9;--card:#fff;--tx:#111827;--tx2:#4b5563;--tx3:#9ca3af;--bd:#e5e7eb;--ok:#16a34a;--warn:#d97706;--bad:#dc2626}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--tx);font:14px/1.7 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}}
.wrap{{max-width:1080px;margin:0 auto;padding:28px 20px 60px}}
h1{{font-size:22px;margin:0 0 4px}}h2{{font-size:16px;margin:28px 0 10px;padding-left:9px;border-left:3px solid #2563eb}}
.sub{{color:var(--tx3);font-size:12px;margin-bottom:18px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}}
.card{{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:14px}}
.card b{{display:block;font-size:24px;line-height:1.2}}.card span{{color:var(--tx3);font-size:12px}}
.card.warn b{{color:var(--warn)}}.card.bad b{{color:var(--bad)}}.card.ok b{{color:var(--ok)}}
.box{{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:16px}}
.row{{display:flex;align-items:center;gap:10px;margin:5px 0;font-size:13px}}
.row .k{{width:170px;flex:none;color:var(--tx2);text-align:right;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.row .bar{{flex:1;height:8px;background:#eef1f5;border-radius:5px;overflow:hidden}}
.row .bar i{{display:block;height:100%}}
.row .v{{width:110px;flex:none;color:var(--tx3);font-size:12px}}
table{{width:100%;border-collapse:collapse;font-size:12.5px}}
th,td{{padding:6px 8px;border-bottom:1px solid var(--bd);text-align:left;vertical-align:top}}
th{{color:var(--tx3);font-weight:500}}td.t{{max-width:520px}}
.ok{{color:var(--ok)}}.note{{font-size:12px;color:var(--tx3);margin-top:10px}}
</style></head><body><div class="wrap">
<h1>数据自检报告</h1>
<div class="sub">生成于 {R["generated"]} · 规则源 <code>biz_rules.py</code>（semantic_drop / judge 同一份）·
只读，不删不改任何数据 · 条目日期跨度 {d_min} ~ {d_max}</div>

<div class="cards">
  <div class="card"><b>{total}</b><span>①库存量总数</span></div>
  <div class="card ok"><b>{R["sem_total"]}</b><span>按现规则仍会被硬过滤</span></div>
  <div class="card warn"><b>{R["judge_iv0_total"]}</b><span>重判不可投（参考）</span></div>
  <div class="card"><b>{R["w1"]}</b><span>重点关注（≥1 亿）</span></div>
  <div class="card bad"><b>{linkbad}</b><span>链接失效</span></div>
  <div class="card"><b>{pct(fill["win"], total)}</b><span>中标单位覆盖率</span></div>
</div>

<h2>一 · 数据从哪来（血统）</h2>
<div class="box">
  <div class="row"><span class="k">分片</span><span class="v" style="width:auto">{' · '.join(f'{ {"items":"首屏","chunk-lead":"线索片","chunk-rest":"其余"} .get(k,k)} {v}' for k, v in by_src.items())}</span></div>
  <div class="row"><span class="k">业务分层</span><span class="v" style="width:auto">{' · '.join(f'{k} {v}' for k, v in sorted(by_g.items()))}</span></div>
  <div class="row"><span class="k">地区</span><span class="v" style="width:auto">{' · '.join(f'{k} {v}' for k, v in by_rg.most_common(10))}</span></div>
  <div class="row"><span class="k">承包模式</span><span class="v" style="width:auto">{' · '.join(f'{k} {v}' for k, v in by_mode.most_common(8))}</span></div>
  <div class="note">抓取平台 Top（按条数）：</div>
  {bar(R["by_p"], total, '#0ea5e9')}
  <div class="note">口径：标题 → <code>semantic_drop()</code> 硬过滤 → <code>judge()</code> 判可投与分层 →
  <code>focus_of()</code> 定 w（≥{BR.AMT_FOCUS_MIN_YI} 亿为重点关注，&lt;1 亿或无金额留库不删）。</div>
</div>

<h2>二 · 字段完整度（缺什么，一眼看见）</h2>
<div class="box">
  {''.join(f'<div class="row"><span class="k">{k}</span><span class="bar"><i style="width:{fill[k]/total*100:.1f}%;background:{"#16a34a" if fill[k]/total>=0.8 else "#d97706" if fill[k]/total>=0.4 else "#dc2626"}"></i></span><span class="v">{fill[k]} · {pct(fill[k], total)}</span></div>' for k in fields)}
  <div class="note">金额档：≥1 亿 <b>{amt_ge1}</b> 条 · &lt;1 亿 <b>{amt_lt1}</b> 条 · 无金额 <b>{amt_none}</b> 条。无金额一律留库不删（§5 口径）。</div>
</div>

<h2>三 · 按现规则反查存量（疑似漏网）</h2>
<div class="box">
  <div class="note">对全部 {total} 条重跑 <code>semantic_drop()</code>，命中即「按今天的规则不该留在库里」。<br>
  ⚠ <b>只列清单，不自动删</b>。历史遗留边界项（约 151 条）是 2026-11-05 裁决时明确保留的，需人工逐条确认后再动。</div>
  <div style="margin:10px 0">{bar(R["sem_by_code"], max(R["sem_total"],1), '#dc2626') if R["sem_by_code"] else '<span class="ok">✅ 0 条命中，存量与现规则一致</span>'}</div>
  <table><thead><tr><th style="width:70px">规则</th><th>标题</th><th style="width:100px">日期</th><th style="width:50px">档</th></tr></thead>
  <tbody>{sem_rows}</tbody></table>
  {'<div class="note">仅展示前 60 条，全量见 数据自检报告.json。</div>' if R["sem_total"] > 60 else ''}
</div>

<h2>四 · 可投 / 不可投（库内 iv 列）与分层</h2>
<div class="box">
  <div class="note">库里 <code>iv</code> 列：可投 <b>{total - iv0}</b> 条 · 不可投 <b>{iv0}</b> 条（不可投的照样留库，
  同业、客户、政策页签还要用；「找商机」只展示可投 + 关注档）。</div>
  <div class="note" style="margin-top:8px">补充参考：把正文 <code>snip</code> 一起喂给今天的 <code>judge()</code> 重判，
  不可投 <b>{R["judge_iv0_total"]}</b> 条。两者<b>不可直接相减</b>——入库时判定以标题为主，
  重判带正文（「标题只有项目名、正文有整套工程实据」会被认成 EPC，如「江苏徐钢 100MW 煤气综合利用热电项目」）。
  差异属判定口径差，不是数据错误，也不自动改写存量。</div>
  <div class="note" style="margin-top:8px">业务分层分布（judge 重判）：</div>
  {bar(R["seg"], total, '#7c3aed')}
</div>

<h2>五 · 结论</h2>
<div class="box">
  <p>① 库存量 <b>{total}</b> 条，分片 {" + ".join(f"{k} {v}" for k, v in by_src.items())}，日期跨度 <b>{d_min} ~ {d_max}</b>。</p>
  <p>② 用同一份 <code>semantic_drop()</code> 重跑全库，<b>{R["sem_total"]}</b> 条命中硬过滤；
  {"<span class='ok'>存量与规则一致，没有该删没删的漏网项。</span>" if R["sem_total"] == 0 else "<span class='bad'>存在疑似漏网，清单见第三节，待人工确认后再动。</span>"}</p>
  <p>④ 可投池 <b>{total - iv0}</b> 条（其中 ≥1 亿 <b>{amt_ge1}</b> 条为重点关注），占全库 {pct(total - iv0, total)}。</p>
  <p>③ 数据短板仍是<b>中标单位覆盖 {pct(fill["win"], total)}、金额覆盖 {pct(fill["amt"], total)}</b>，
  这决定「谁中标 / 多少钱」类问题只能部分回答，属采集侧待补，不是过滤问题。</p>
  <p class="note">本报告由 <code>biz-radar-tools/selfcheck_report.py</code> 生成，数字全部实测；重跑即更新。</p>
</div>
</div></body></html>'''

    out_html = os.path.join(ROOT, '数据自检报告.html')
    if '--out' in sys.argv:
        out_html = sys.argv[sys.argv.index('--out') + 1]
    open(out_html, 'w', encoding='utf-8').write(html)

    print(f'①库总数 {total} · 规则命中 {R["sem_total"]} · 不可投 {R["judge_iv0_total"]} · '
          f'链接失效 {linkbad} · 中标覆盖 {pct(fill["win"], total)}')
    print('报告：', out_html)
    print('JSON：', out_json)


if __name__ == '__main__':
    main()
