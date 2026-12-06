#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""商机雷达唯一邮件生成/发送入口：日报、重大插发、周报。

默认：沙箱读取正式站同快照，GitHub Actions 读取刚发布的仓库快照。
只读业务数据，不调用采集，不改①库，不另写 investable 判定。
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import smtplib
import sys
import time
import uuid
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formatdate

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from preflight import require_briefing
require_briefing('send_daily.py')

from mail_data import load_snapshot
from mail_rules import daily_routes, date_of, recent, root_key, title_of, unique
from biz_rules import judge

OWNER = '3072871455@qq.com'

# ── 日期一律用北京时间（2026-12-04 事故 §5.161）────────────────────────
# GitHub runner 的 dt.date.today() 是 UTC：北京 12-04 06:48 时 UTC 还是 12-03（周四）。
# 结果 team_gate 把「周五早上」当成「周四」→ 给 6 个同事误发了一封周报。
# 所有「今天 / 星期几 / 距上次几天」的判断都必须按北京日期，否则跨零点附近全错位。
CN_TZ = dt.timezone(dt.timedelta(hours=8))


def now_cn():
    return dt.datetime.now(CN_TZ)


# ── 同事线总开关（2026-12-07 用户指令：「别给我同事发邮件了」）──────────
# 默认 **关闭**。只有显式 MAIL_TEAM_ENABLED=1 才可能发，且还要再过 team_gate。
# 为什么必须这么硬：team_gate 只管「哪天、隔几天」，管不住「几点」和「谁触发的」。
# 12-07 凌晨 01:00 那封，日期判定是对的（确实是周一），只是被看门狗跨零点补跑带出去。
TEAM_ENABLED = (os.environ.get('MAIL_TEAM_ENABLED') or '').strip() in ('1', 'true', 'yes', 'on')

# ── 发信时间窗（2026-12-07 事故 §5.164）──────────────────────────────
# 北京时间 07:30 之前、21:30 之后，任何邮件都不发（--dry 预览不受限）。
# 为什么：看门狗在 00:20 判定「今天还没跑」→ 补跑 → 连带发信，凌晨 1 点收信。
# 时段这一维度以前完全没有，只判日期，所以跨零点就漏。
SEND_WINDOW = (dt.time(7, 30), dt.time(21, 30))

# ── 同事线专属时段：工作日 09:00–17:30（2026-12-07 用户指令）────────────
# 用户原话：「给我同事发邮件最好调在上午 9 点到晚上 5 点半这个时间段之间，
# 过了这个时间段其他的时间都不要发」。
# 这是在上面的全局时间窗之外**再收一层**，两段都要满足才发。
TEAM_WINDOW = (dt.time(9, 0), dt.time(17, 30))

_TODAY_OVERRIDE = (os.environ.get('MAIL_TODAY') or '').strip()
TODAY = dt.date.fromisoformat(_TODAY_OVERRIDE) if _TODAY_OVERRIDE else now_cn().date()


def off_hours():
    """当前北京时刻是否在禁发时段。返回 (是否禁发, 说明)。"""
    if _TODAY_OVERRIDE:
        return False, ''          # 测试模式按指定日期跑，不受真实时钟限制
    now = now_cn()
    if now.time() < SEND_WINDOW[0] or now.time() > SEND_WINDOW[1]:
        return True, 'MAIL_OFF_HOURS 北京时间 %s 不在发信时段（%s–%s），本次不发' % (
            now.strftime('%H:%M'),
            SEND_WINDOW[0].strftime('%H:%M'), SEND_WINDOW[1].strftime('%H:%M'))
    return False, ''
STATE_PATH = os.environ.get('MAIL_STATE') or os.path.join(HERE, 'raw', 'mail_state.json')
DELIVERY_LOG = os.environ.get('MAIL_DELIVERY_LOG') or os.path.join(HERE, 'raw', 'mail_delivery_log.jsonl')
RECIPIENTS_PATH = os.environ.get('MAIL_RECIPIENTS') or os.path.join(HERE, 'raw', 'mail_recipients.json')


def recipients_table():
    if not os.path.isfile(RECIPIENTS_PATH):
        return {}
    with open(RECIPIENTS_PATH, encoding='utf-8') as handle:
        return json.load(handle)


def esc(value):
    return html.escape(str(value if value is not None else ''), quote=True)


def link(row, length=72):
    title = esc(title_of(row)[:length])
    url = row.get('url') or row.get('u') or ''
    if re.match(r'^https?://', url):
        return '<a href="%s" style="color:#0f4a9e;text-decoration:none">%s</a>' % (esc(url), title)
    return title


def plain_line(row):
    return '%s %s %s' % (date_of(row) or '日期待核', title_of(row), row.get('url') or '')


def load_state():
    try:
        with open(STATE_PATH, encoding='utf-8') as f:
            data = json.load(f)
        # 2026-12-03 补：原来只放行 sent/spot/daily，把 weekly 和 team 丢了。
        # 后果：save_state 写的 state['weekly'] / state['team'] 下次读回来变成空，
        #       同事名单的「距上次≥3 天」闸门永远读到 0 → 等于没有闸门。
        #       （今天加 team_gate 时实测出来的，不是理论问题。）
        return {'sent': data.get('sent') or {}, 'spot': data.get('spot') or {},
                'daily': data.get('daily') or {}, 'weekly': data.get('weekly') or {},
                'team': data.get('team') or {}}
    except FileNotFoundError:
        return {'sent': {}, 'spot': {}, 'daily': {}, 'weekly': {}, 'team': {}}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    cutoff = (TODAY - dt.timedelta(days=14)).isoformat()
    state['sent'] = {k: v for k, v in state['sent'].items() if v >= cutoff}
    state['spot'] = {k: v for k, v in state['spot'].items() if v >= cutoff}
    # 2026-11-27 §5.124：daily 只留最近一次，用于「同一天只发一封」硬锁。
    dl = state.get('daily') or {}
    if dl.get('date') and dl['date'] < (TODAY - dt.timedelta(days=7)).isoformat():
        state['daily'] = {}
    state['updated'] = now_cn().isoformat(timespec='seconds')
    temp = STATE_PATH + '.tmp'
    with open(temp, 'w', encoding='utf-8') as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write('\n')
    os.replace(temp, STATE_PATH)


def team_gate(cfg=None):
    """同事名单的频率闸门（2026-12-03 用户拍板）。

    用户原话：「这六个邮箱是我同事的邮箱……但是记好只能发一次啊。别别别那个
    别那个骚扰他们……最好只一周发一次（周五九点更新完后）或者三天发一次
    （周一周四）」。落地为两道保险，任一不满足就不发：

      ① 只在配置的星期发（默认周一 / 周四）；
      ② 距上一次成功发给同事，至少间隔 cfg.team_schedule.min_gap_days 天（默认 3）；
      ③ 只在 09:00–17:30 之间发（2026-12-07 用户指令，见 TEAM_WINDOW）。

    为什么需要 ②：周一/周四本来天然间隔 3~4 天，但补跑、手工重跑会让同一天变成
    两封。② 用 `state['team']` 里记的上次日期兜底，同周不会因为补跑多发一封。

    返回 (ok, why)。ok=False 时 why 是给人看的一句话。
    """
    cfg = cfg or recipients_table()
    sched = cfg.get('team_schedule') or {}
    weekdays = sched.get('weekdays') or [1, 4]
    gap_days = int(sched.get('min_gap_days') or 3)

    # 同一北京自然日最多一封（硬锁，防 state 未落库时补跑重发）
    _last = (load_state().get('team') or {})
    if (_last.get('date') or '')[:10] == TODAY.isoformat():
        return False, 'TEAM_ALREADY_TODAY 今天 %s 已给同事发过一封（%s），不再重复' % (
            TODAY.isoformat(), _last.get('at') or '')

    # 同事专属时段 09:00–17:30（2026-12-07 用户指令）。不在这个钟点内一律不发，
    # 哪怕日期、间隔都对。工作日白天发才不打扰人，凌晨/夜里发等于骚扰。
    _tn = (os.environ.get('MAIL_TEAM_NOW') or '').strip()   # 测试钩子，生产不设
    if _tn or not _TODAY_OVERRIDE:
        _now = dt.datetime.fromisoformat(_tn).time() if _tn else now_cn().time()
        if _now < TEAM_WINDOW[0] or _now > TEAM_WINDOW[1]:
            return False, 'TEAM_OFF_HOURS 北京时间 %s 不在同事发送时段（%s–%s）；本次不发' % (
                _now.strftime('%H:%M'),
                TEAM_WINDOW[0].strftime('%H:%M'), TEAM_WINDOW[1].strftime('%H:%M'))

    # date.isoweekday(): 周一=1 … 周日=7
    if TODAY.isoweekday() not in weekdays:
        names = {1: '周一', 2: '周二', 3: '周三', 4: '周四', 5: '周五', 6: '周六', 7: '周日'}
        want = ' / '.join(names.get(d, str(d)) for d in weekdays)
        return False, 'TEAM_NOT_SCHEDULED 今天%s不在同事发送日（%s）；同事名单保持安静' % (
            names.get(TODAY.isoweekday(), ''), want)

    last = (load_state().get('team') or {})
    last_date = last.get('date') or ''
    if last_date:
        try:
            prev = dt.date.fromisoformat(last_date[:10])
        except ValueError:
            prev = None
        if prev:
            gap = (TODAY - prev).days
            if gap < gap_days:
                return False, 'TEAM_TOO_SOON 上次发给同事是 %s（%d 天前，要求至少 %d 天）；本次不发，避免打扰' % (
                    last_date[:10], gap, gap_days)
    return True, ''


def daily_gate(state, snapshot, force=False, mode='daily'):
    """同一天只发一封日报 / 周报，且不发「数据还没更新」的旧快照。

    2026-11-27 §5.124 事故：当天 mail 跑了 4 次（14:19 / 14:47 / 19:05 / 20:00），
    4 封主题完全相同的日报进了同一个收件箱；前 2 封用的还是 dataAsOf=11-26 的旧数据。
    根因：`--tag 日报` 没有任何幂等判断，daily 每成功一次就触发一次 mail。
    判据两条：① 快照数据日期必须等于今天（否则是旧数据，不值得发）；
              ② 今天已经发过就不再发。`--force` 可人工强发。

    2026-11-30 §5.128：上面只锁了 daily，**周一自动触发的周报没锁**——当天两个
    更新 run 各触发一次 mail.yml，周报就发了两封（05:43 / 06:34，主题一字不差）。
    现在按 mode 分别记锁：daily → state['daily']，weekly → state['weekly']。
    数据日期校验只对 daily 生效：周报本来就是「这一周」的汇总，周一早上库里
    还是上周五的数据属正常，不该因此拒发。
    """
    today = TODAY.isoformat()
    as_of = str((snapshot.get('meta') or {}).get('dataAsOf') or '')[:10]
    if force:
        return True, ''
    last = state.get(mode) or {}
    if last.get('date') == today:
        label = '周报' if mode == 'weekly' else '日报'
        return False, 'ALREADY_SENT 今日 %s 已发过%s（asOf=%s，messageId %s）；如需重发加 --force' % (
            today, label, last.get('asOf') or '—', (last.get('messageId') or '—'))
    # ★ 2026-12-03 用户拍板「每天必发」，去掉原来的 DATA_STALE 拒发 ★
    #   原逻辑：dataAsOf 早于今天 → 判「数据未更新」→ 整封不发。
    #   后果：12-01 之后库里再没新公告（源头确实没新项目），于是 12-02、12-03
    #   两天都没有邮件。用户看到的是「系统坏了」，而不是「今天没新项目」——
    #   沉默和故障在他那边长得一模一样。用户明确要求：哪怕零新增也要每天有一封，
    #   让「今天没新东西」变成一句明说，而不是靠收件箱空着去猜。
    #   仍然保留「今天已发过就不再发」的幂等锁（上面那段），避免一天发多封。
    #   数据日期由邮件正文的「数据截止」一行体现，不再当拒发理由。
    return True, ''


def delivery_record(mode, status, subject='', recipients=None, error='', snapshot=None, counts=None, message_ids=None):
    return {
        'at': now_cn().isoformat(timespec='seconds'), 'mode': mode, 'status': status,
        'subject': subject, 'recipients': recipients or [], 'error': error,
        'messageIds': message_ids or [], 'dataAsOf': str((snapshot or {}).get('meta', {}).get('dataAsOf') or ''),
        'items': (snapshot or {}).get('counts', {}).get('items', 0),
        'snapshotSha256': (snapshot or {}).get('sha256', ''), 'counts': counts or {},
    }


def write_delivery(record):
    os.makedirs(os.path.dirname(DELIVERY_LOG), exist_ok=True)
    with open(DELIVERY_LOG, 'a', encoding='utf-8') as f:
        f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + '\n')
    print('MAIL_RESULT ' + json.dumps(record, ensure_ascii=False, sort_keys=True))
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as f:
            f.write('\n### 邮件%s\n\n- 状态：**%s**\n- 主题：%s\n- 收件人：%s\n- 数据：①库 %s 条，截止 %s\n- 错误：%s\n' % (
                record['mode'], record['status'], esc(record['subject']), esc(','.join(record['recipients'])),
                record['items'], record['dataAsOf'] or '—', esc(record['error'] or '无')))


def credentials():
    user = os.environ.get('MAIL_USER', '').strip()
    password = os.environ.get('MAIL_PASS', '').strip()
    if user and password:
        return user, password
    path = os.path.expanduser('~/.digest_smtp.json')
    if os.path.isfile(path):
        with open(path, encoding='utf-8') as f:
            config = json.load(f)
        return config['user'].strip(), config['pass'].strip()
    raise RuntimeError('缺少 MAIL_USER/MAIL_PASS 或 ~/.digest_smtp.json，未发送')


def send_mail(subject, text, html_body, to):
    user, password = credentials()
    message = MIMEMultipart('alternative')
    message.attach(MIMEText(text, 'plain', 'utf-8'))
    message.attach(MIMEText(html_body, 'html', 'utf-8'))
    message['Subject'] = Header(subject, 'utf-8')
    message['From'] = user
    message['To'] = to
    message['Date'] = formatdate(localtime=True)
    message_id = '<%s@biz-radar.local>' % uuid.uuid4().hex
    message['Message-ID'] = message_id
    server = smtplib.SMTP_SSL('smtp.qq.com', 465, timeout=45)
    try:
        server.login(user, password)
        refused = server.sendmail(user, [to], message.as_string())
        if refused:
            raise RuntimeError('SMTP 部分拒收：%s' % refused)
    finally:
        try:
            server.quit()
        except Exception:
            server.close()
    print('SMTP_ACCEPTED %s %s' % (to, message_id))
    return message_id


def table(rows, kind='news', empty='本时间窗无符合条件的新增，不拿旧闻凑数。'):
    if not rows:
        return '<p style="color:#7a8494;font-size:12.5px;margin:4px 0">%s</p>' % esc(empty)
    if kind == 'biz':
        heads = ('日期', '项目/标题', '地区', '金额', '档位')
    elif kind == 'lead':
        heads = ('日期', '产业投资线索', '阶段 / 能源配套 / 核验')
    elif kind == 'digest':
        heads = ('日期', '情报/标题', '来源')
    else:
        heads = ('日期', '新闻标题（不限地域）', '类型/来源')
    out = ['<table role="presentation" style="border-collapse:collapse;width:100%;table-layout:fixed">',
           '<tr>' + ''.join('<th style="border-bottom:1px solid #dce3ed;padding:6px 5px;text-align:left;font-size:12px;background:#f4f7fb">%s</th>' % x for x in heads) + '</tr>']
    for row in rows:
        if kind == 'biz':
            amount = row.get('amtTxt') or (('%g 亿' % row['amt']) if row.get('amt') else '—')
            cells = (date_of(row), link(row), row.get('rg') or row.get('city') or '—', amount, (row.get('g') or '—').upper())
        elif kind == 'lead':
            label = '%s · %s · %s · %s' % (
                row.get('leadStage') or '阶段待核', row.get('leadIndustry') or '高耗能产业',
                row.get('energyOpportunity') or '能源配套待核', row.get('sourceStatus') or '待核')
            cells = (date_of(row) or '待核', link(row), label)
        elif kind == 'digest':
            label = row.get('src') or row.get('s') or row.get('source') or row.get('tag') or row.get('chan') or '—'
            cells = (date_of(row) or '待核', link(row), label)
        else:
            label = row.get('src') or row.get('s') or row.get('source') or row.get('tag') or row.get('chan') or '—'
            label = '新闻 · ' + str(label)
            if row.get('is_old'):
                label = str(label) + ' · 前报'
            if not date_of(row):
                label = str(label) + ' · 日期待核'
            cells = (date_of(row) or '待核', link(row), label)
        out.append('<tr>' + ''.join('<td style="border-bottom:1px solid #edf0f4;padding:7px 5px;font-size:12px;line-height:1.5;vertical-align:top;word-break:break-all">%s</td>' % (
            cell if index == 1 else esc(cell)) for index, cell in enumerate(cells)) + '</tr>')
    out.append('</table>')
    return ''.join(out)


def section(title, rows, kind='news', empty=None):
    body = table(rows, kind, empty or '本时间窗无符合条件的新增，不拿旧闻凑数。')
    return '<section style="margin:0 0 18px"><h3 style="font-size:14px;color:#123f73;margin:0 0 7px;border-left:3px solid #2978c8;padding-left:8px">%s <span style="color:#7a8494;font-weight:400">%d 条</span></h3>%s</section>' % (
        esc(title), len(rows), body)


def alerts(snapshot):
    out = []
    asof = str(snapshot['meta'].get('dataAsOf') or '')[:10]
    if asof:
        gap = (TODAY - dt.date.fromisoformat(asof)).days
        if gap > 3:
            out.append('①库最新公告日期为 %s，已 %d 天未出现更新' % (asof, gap))
    metal_date = str((snapshot['core'].get('metals') or {}).get('updated') or '')[:10]
    if metal_date:
        gap = (TODAY - dt.date.fromisoformat(metal_date)).days
        if gap > 3:
            out.append('金属行情更新至 %s，已 %d 天未更新' % (metal_date, gap))
    ov_dates = [date_of(x) for x in snapshot['oversea'] if date_of(x)]
    if ov_dates:
        gap = (TODAY - dt.date.fromisoformat(max(ov_dates))).days
        if gap > 3:
            out.append('出海速览最新事件日期为 %s，已 %d 天未更新' % (max(ov_dates), gap))
    return out


def frame(snapshot, subtitle, sections, warning=''):
    source = '正式站同快照' if snapshot['source'].startswith('online:') else '本次发布仓库快照'
    head = ('<div style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Microsoft YaHei,sans-serif;max-width:760px;color:#17233b">'
            '<h2 style="font-size:19px;margin:0 0 5px">商机雷达 · %s</h2>'
            '<p style="font-size:12px;color:#65738b;margin:0 0 12px">%s · %s · ①库 %d 条 · 公告截止 %s · 快照 %s</p>'
            '<p style="font-size:12px;margin:0 0 14px"><a href="https://zhouqingy.github.io/biz-radar/" style="color:#0f4a9e">打开完整平台</a>（政策、项目、竞争情报与①库均按同一快照）</p>')
    head %= (esc(subtitle), TODAY.isoformat(), source, len(snapshot['items']), esc(snapshot['meta'].get('dataAsOf') or '—'), snapshot['sha256'][:12])
    tail = ('<p style="font-size:11px;color:#8792a5;border-top:1px solid #e6ebf2;padding-top:10px;margin-top:18px">'
            '<b>两类来源请分开读：</b>「平台商机更新」来自①库，已按江浙沪皖（钢铁不受地域限制）收录，带档位与金额；'
            '「行业新闻」来自公开新闻，不限地域、只做内容归类，未做商机判定，不代表可投。'
            '出海主区只收“可确认中资主体 + 主业能源设施 + 具体项目动作”；产业投资线索只表示潜在能源配套方向，拟投/磋商不等于正式落地，也不进入①库。'
            '纯市场新闻仅在“市场参考”展示；①库能投判定仍由 biz_rules.judge() 统一执行。</p></div>')
    return head + warning + ''.join(sections) + tail


def daily_content(snapshot):
    routes = daily_routes(snapshot, TODAY)
    watch = [x for x in snapshot['items'] if x.get('w') in (1, '1')
             and judge(x.get('t'), x.get('snip') or '').get('investable')]
    routes['watch7'] = unique(recent(watch, 7, TODAY))[:6]
    state = load_state()
    for row in routes['oversea7']:
        row['is_old'] = bool(state['sent'].get(root_key(title_of(row))))
    al = alerts(snapshot)
    warning = ''
    if al:
        warning = '<div style="background:#fff7e6;border:1px solid #ebc56d;padding:9px 12px;margin:0 0 14px;font-size:12px"><b>数据提醒</b><br>%s</div>' % '<br>'.join(esc(x) for x in al)
    sections = [
        section('平台商机更新｜近 3 天 A/B 档（江浙沪皖已收录）', routes['biz3'], 'biz'),
        section('平台商机更新｜近 7 天其余新增（江浙沪皖已收录）', routes['plat7'], 'biz',
                '近 7 天除上述 A/B 档外，无其他新增收录。'),
        section('重点关注项目近 7 天动态', routes['watch7'], 'news', '近 7 天无重点关注主业项目新动态。'),
        section('中资出海项目近 7 天', routes['oversea7']),
        section('产业投资线索｜潜在能源配套（近 30 天）', routes['industry30'], 'lead',
                '近 30 天无新增或状态变化的中资高耗能产业投资线索。'),
        section('行业新闻｜项目动态（近 7 天，不限地域）', routes['projects7'], 'news',
                '近 7 天无符合主业范围的项目类新闻。'),
        section('行业新闻｜政策动态（近 30 天，不限地域）', routes['policies30'], 'news', '近 30 天无新政策；旧政策不在邮件里冒充新增，请查平台政策档。'),
        section('竞争情报近 30 天', routes['digest30'], 'digest'),
        section('市场参考（非项目级）', routes['market7'], 'news', '近 7 天无需要保留的主业市场参考。'),
        section('4～10 天前商机回顾', routes['reviewBiz'], 'biz'),
        section('4～10 天前出海回顾', routes['reviewOversea']),
    ]
    names = ('平台·近3天A/B商机', '平台·近7天其余新增', '重点关注7天', '中资出海7天', '产业投资线索30天',
             '新闻·项目动态7天', '新闻·政策30天', '竞争情报30天', '市场参考7天', '商机回顾', '出海回顾')
    keys = ('biz3', 'plat7', 'watch7', 'oversea7', 'industry30', 'projects7', 'policies30', 'digest30',
            'market7', 'reviewBiz', 'reviewOversea')
    lines = ['商机雷达每日简报 %s' % TODAY, '①库 %d 条，公告截止 %s' % (len(snapshot['items']), snapshot['meta'].get('dataAsOf'))]
    lines += ['', '数据提醒：' + '；'.join(al)] if al else []
    for name, key in zip(names, keys):
        lines += ['', '【%s】%d 条' % (name, len(routes[key]))]
        lines += [plain_line(x) for x in routes[key]] or ['无']
    counts = dict((key, len(routes[key])) for key in keys)
    return frame(snapshot, '每日简报', sections, warning), '\n'.join(lines), routes, counts


def spot_content(snapshot):
    routes = daily_routes(snapshot, TODAY)
    state = load_state()
    events = []
    for row in routes['biz3']:
        if date_of(row) == TODAY.isoformat() and (row.get('g') or '').upper() == 'A' and (row.get('amt') or 0) >= 1:
            events.append(row)
    for row in routes['oversea7']:
        if date_of(row) == TODAY.isoformat() and row.get('tier') == 'S':
            events.append(row)
    events = unique(events)
    fresh = [x for x in events if not state['spot'].get(root_key(title_of(x)))]
    if not fresh:
        return None, '', [], {'events': len(events), 'fresh': 0}
    sections = [section('今日公告级重大事件', fresh)]
    text = '重大事件速递 %s\n' % TODAY + '\n'.join(plain_line(x) for x in fresh)
    return frame(snapshot, '重大事件速递', sections), text, fresh, {'events': len(events), 'fresh': len(fresh)}


def weekly_content(snapshot):
    routes = daily_routes(snapshot, TODAY)
    biz7 = recent([x for x in snapshot['items'] if (x.get('g') or '').upper() in ('A', 'B')], 7, TODAY)
    biz7.sort(key=lambda x: x.get('amt') or 0, reverse=True)
    plat_week = unique(list(unique(biz7)) + list(routes.get('plat7') or []))[:15]
    sections = [
        section('平台商机更新｜本周（江浙沪皖已收录，按金额）', plat_week, 'biz'),
        section('本周中资出海项目', routes['oversea7']),
        section('产业投资线索｜潜在能源配套（近 30 天）', routes['industry30'], 'lead'),
        section('行业新闻｜项目动态（近 7 天，不限地域）', routes['projects7'], 'news'),
        section('行业新闻｜政策动态（近 30 天，不限地域）', routes['policies30'], 'news'),
        section('竞争情报近 30 天', routes['digest30'], 'digest'),
    ]
    counts = {'weeklyBiz': len(plat_week), 'oversea7': len(routes['oversea7']),
              'industry30': len(routes['industry30']),
              'projects7': len(routes['projects7']), 'policies30': len(routes['policies30']), 'digest30': len(routes['digest30'])}
    names = ('平台商机更新（本周）', '中资出海7天', '产业投资线索30天',
             '新闻·项目动态7天', '新闻·政策30天', '竞争情报30天')
    keys = ('weeklyBiz', 'oversea7', 'industry30', 'projects7', 'policies30', 'digest30')
    lines = ['商机雷达周报 %s' % TODAY,
             '①库 %d 条，公告截止 %s' % (len(snapshot['items']), snapshot['meta'].get('dataAsOf'))]
    for name, key in zip(names, keys):
        rows = plat_week if key == 'weeklyBiz' else routes[key]
        lines += ['', '【%s】%d 条' % (name, len(rows))]
        lines += [plain_line(x) for x in rows] or ['无']
    return frame(snapshot, '每周汇总', sections), '\n'.join(lines), counts


def output_preview(directory, mode, subject, text, html_body, snapshot, counts, routes=None):
    os.makedirs(directory, exist_ok=True)
    base = os.path.join(directory, mode)
    with open(base + '.html', 'w', encoding='utf-8') as f:
        f.write(html_body)
    with open(base + '.txt', 'w', encoding='utf-8') as f:
        f.write(text)
    with open(base + '.json', 'w', encoding='utf-8') as f:
        json.dump({'subject': subject, 'snapshot': {k: snapshot[k] for k in ('source', 'meta', 'counts', 'blocks', 'sha256')},
                   'counts': counts, 'routes': routes}, f, ensure_ascii=False, indent=2, default=str)
    print('PREVIEW %s' % base)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--to', default=OWNER)
    parser.add_argument('--group', choices=('daily', 'team'), default='',
                        help='daily=本人每日；team=同事每周（需 --i-approve-team）')
    parser.add_argument('--i-approve-team', action='store_true',
                        help='确认已由本人审核，才允许向同事名单发送')
    parser.add_argument('--tag', default='审')
    parser.add_argument('--force', action='store_true',
                        help='忽略「同一天只发一封」硬锁与数据日期校验，人工强发')
    parser.add_argument('--dry', action='store_true', help='只生成预览，绝不发送或写已发状态')
    parser.add_argument('--weekly', action='store_true')
    parser.add_argument('--spot', action='store_true')
    parser.add_argument('--output-dir', default='')
    parser.add_argument('--mail', nargs='?', const=OWNER, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.mail:
        args.to = args.mail
    if args.group:
        cfg = recipients_table()
        key = 'daily' if args.group == 'daily' else 'team_weekly'
        roster = [x for x in (cfg.get(key) or []) if x]
        if not roster:
            print('NO_RECIPIENTS 收件人表缺少 %s' % key)
            return 2
        if args.group == 'team':
            # 2026-12-07 用户指令：「别给我同事发邮件了」。默认关闭，必须显式开。
            if not TEAM_ENABLED:
                print('TEAM_DISABLED 同事线已关闭（2026-12-07 用户指令）；'
                      '确需发送时显式设置 MAIL_TEAM_ENABLED=1')
                return 0
            # 2026-12-03 用户拍板：同事名单改为「周一 / 周四 + 距上次≥3 天」自动发送，
            # 不再每次都要 --i-approve-team（那会漏发）；频率闸门见 team_gate()。
            ok, why = team_gate(cfg)
            if not ok:
                print(why)
                return 0
            args.weekly = True
        args.to = ','.join(roster)
        print('RECIPIENTS %s %s' % (key, ','.join(roster)))
    mode = 'weekly' if args.weekly else ('spot' if args.spot else 'daily')
    recipients = [x.strip() for x in args.to.split(',') if x.strip()]
    snapshot = load_snapshot()
    routes = None
    if mode == 'weekly':
        html_body, text, counts = weekly_content(snapshot)
        subject = '【商机雷达·周报】%s 周' % TODAY.isoformat()
    elif mode == 'spot':
        html_body, text, events, counts = spot_content(snapshot)
        subject = '【商机雷达·重大】%d 条 · %s' % (len(events), TODAY.isoformat())
        routes = {'events': [dict(x) for x in events]}
        if not events:
            if not args.dry:
                write_delivery(delivery_record(mode, 'skipped', '今日无未发重大事件', recipients, snapshot=snapshot, counts=counts))
            else:
                print('SPOT_SKIPPED 今日无未发重大事件')
            return 0
    else:
        html_body, text, routes, counts = daily_content(snapshot)
        subject = '【商机雷达·%s】每日简报 %s' % (args.tag, TODAY.isoformat())
    if args.output_dir:
        output_preview(args.output_dir, mode, subject, text, html_body, snapshot, counts, routes)
    if args.dry:
        print('DRY_OK %s %s' % (mode, json.dumps(counts, ensure_ascii=False)))
        return 0

    # 2026-12-07 §5.164：禁发时段（北京 07:30–21:30 之外）一律不发，也不写已发状态。
    _off, _why = off_hours()
    if _off:
        print(_why)
        write_delivery(delivery_record(mode, 'skipped', _why, recipients,
                                       snapshot=snapshot, counts=counts))
        return 0

    if mode in ('daily', 'weekly'):
        ok, why = daily_gate(load_state(), snapshot, force=args.force, mode=mode)
        if not ok:
            print(why)
            write_delivery(delivery_record(mode, 'skipped', why, recipients,
                                           snapshot=snapshot, counts=counts))
            return 0
    message_ids = []
    try:
        for recipient in recipients:
            message_ids.append(send_mail(subject, text, html_body, recipient))
    except Exception as exc:
        write_delivery(delivery_record(mode, 'failed', subject, recipients, str(exc), snapshot, counts, message_ids))
        return 1
    state = load_state()
    if mode == 'daily':
        state['daily'] = {'date': TODAY.isoformat(),
                          'at': now_cn().isoformat(timespec='seconds'),
                          'asOf': str((snapshot.get('meta') or {}).get('dataAsOf') or ''),
                          'messageId': message_ids[0] if message_ids else ''}
        for row in routes['oversea7']:
            state['sent'][root_key(title_of(row))] = TODAY.isoformat()
    elif mode == 'spot':
        for row in routes['events']:
            state['spot'][root_key(title_of(row))] = TODAY.isoformat()
    elif mode == 'weekly':
        state['weekly'] = {'date': TODAY.isoformat(),
                           'at': now_cn().isoformat(timespec='seconds'),
                           'asOf': str((snapshot.get('meta') or {}).get('dataAsOf') or ''),
                           'messageId': message_ids[0] if message_ids else ''}
        # 只有发给同事名单时才记 team 锁（本人周报不占这个闸门）
        if args.group == 'team':
            state['team'] = {'date': TODAY.isoformat(),
                             'at': now_cn().isoformat(timespec='seconds'),
                             'count': len(recipients),
                             'messageIds': message_ids}
    save_state(state)
    write_delivery(delivery_record(mode, 'sent', subject, recipients, snapshot=snapshot, counts=counts, message_ids=message_ids))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
