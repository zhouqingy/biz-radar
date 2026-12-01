#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""push_raw.py · 沙箱每日采集后推送 raw（只推会变的数据文件，一行命令）

════════════════════════════════════════════════════════════════════════
为什么单独写这个（2026-12-01 §5.137）
════════════════════════════════════════════════════════════════════════
沙箱任务的提示词里原本要写一长串 shell 拼 `本地:仓库路径`，实测踩到三个坑：
  ① `sed 's|^|./&:tools/|'` 的 `&` 会把整个匹配重复一遍，拼出 `./:tools/raw/x.json` 废路径；
  ② `echo "$f:tools/$f"` 里的 `\t` 被 shell 当转义吃掉，变成 `x.jsonools/raw/x.json`；
  ③ 把 raw/ 下 114 个文件全推，中途 `Remote end closed connection`（太大），
     而且会连带推缓存、验证码图这类不该进仓库的东西。
所以固化成脚本：**只推白名单里的采集数据文件**，路径拼接在 Python 里做，不经过 shell 转义。

用法：
  python3.11 push_raw.py            # 真正推送
  python3.11 push_raw.py --dry-run  # 只看会推哪些、多大
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, 'raw')

# 白名单：每日采集真正会变的文件。加源就往这里加，不做通配
# （通配会把 raw/ 下 100+ 个缓存、验证码图、探测中间产物一起带上去）。
FILES = [
    'jiangsu.json', 'zhejiang.json', 'anhui.json', 'hefei.json', 'shanghai.json',
    'invest_zj.json', 'invest_js.json', 'invest_pick.json',
    'bjx_news.json', 'oversea_flash.json', 'oversea_manual.json',
    # 首推时若 crawl_health.json 存在也带上（CI 会覆盖写，但沙箱也记一份不冲突）
    'crawl_health.json',
]


def main(argv):
    dry = '--dry-run' in argv
    pairs, total = [], 0
    for name in FILES:
        p = os.path.join(RAW, name)
        if not os.path.isfile(p):
            continue
        sz = os.path.getsize(p)
        total += sz
        pairs.append('%s:%s' % (p, 'tools/raw/' + name))
    if not pairs:
        print('[push_raw] raw/ 下没有可推的采集文件')
        return 1
    print('[push_raw] 待推 %d 个文件，合计 %.1f MB' % (len(pairs), total / 1048576.0))
    for x in pairs:
        print('   ', os.path.basename(x.split(':')[0]))

    sys.path.insert(0, HERE)
    import gh_push_many as g
    tok = g._token()
    if not tok:
        print('[push_raw] ❌ 取不到 GitHub token（/root/.config/bizradar/gh_token）')
        return 2

    # ★★ 2026-12-01 §5.138 血的教训：必须先查「本地是不是比远端旧」 ★★
    # 踩坑经过：写完后直接真跑，用本地 11-30 的陈旧 raw 覆盖了远端较新的数据——
    #   invest_js.json -14941 行、oversea_flash.json -363 行，一次推送吃掉一万多条。
    #   底稿 §5.131 早写过「本地 raw 是陈旧快照」，但脚本没做任何拦截。
    #
    # ⚠ 第一版防护用「文件大小」判，实测**对最大的三个文件完全失效**：
    #   Contents API 对 >1MB 的文件不返回 size（返回 0），于是 rsize=0 → 判「远端没有」→ 放行。
    #   而这次事故恰恰是 invest_js（1MB+）造成的。**校验看着有、实际没生效，最危险。**
    # 现在改用**内容 sha 比对**：本地内容算 git blob sha1，与远端树的 blob sha 比。
    #   完全相同 → 无需推；不同 → 再比条数，本地条数少于远端才判「陈旧」。
    import hashlib

    def _blob_sha(path):
        """算 git blob sha1（与 GitHub 树里的 sha 同一算法）。"""
        data = open(path, 'rb').read()
        h = hashlib.sha1()
        h.update(b'blob %d\0' % len(data))
        h.update(data)
        return h.hexdigest()

    def _count_of(d):
        """从一个已解析的 JSON 对象里数「条数」。本地/远端共用同一套判据。
        ⚠ 2026-12-01 §5.140：原先只认 items/records/list/rows，
          而 invest_pick.json 的列表放在 A / B（10 + 158 条），于是本地和远端都数成 0，
          条数比对恒成立 → 132KB 的文件直接被放行。**统计口径不全 = 防护又白写一次。**
        现在：先认常见键，再兜底「所有 list 值长度之和」，最后认 total_raw。"""
        if isinstance(d, list):
            return len(d)
        if not isinstance(d, dict):
            return -1
        for k in ('items', 'records', 'list', 'rows'):
            if isinstance(d.get(k), list):
                return len(d[k])
        n = sum(len(v) for v in d.values() if isinstance(v, list))
        if n:
            return n
        if isinstance(d.get('total_raw'), int):
            return d['total_raw']
        return 0

    def _items(path):
        """本地文件条数：解析失败返回 -1（表示无法判断）。"""
        try:
            d = json.load(open(path, encoding='utf-8'))
        except Exception:
            return -1
        return _count_of(d)

    def _remote_items(remote, tok):
        """取远端文件条数。用 raw.githubusercontent（不走 API 限流、无 1MB 限制）。
        取不到返回 -1。调用方见到 -1 必须**跳过不推**（fail-closed），不能放行。

        ★ 2026-12-01 §5.142：这条链路是**随机抖动**，不是「慢」★
          实测同一进程内连下 invest_zj 两次：第 1 次 319.8 秒超时、第 2 次 41.8 秒成功。
          同一天 invest_zj 还出现过 244 秒超时、45.9 秒成功。
          所以**加长单次超时没用，重试才有效**：3 次 × 90 秒，命中一次就够。
          原来只试一次且 25 秒超时，把「本该放行」的 zhejiang（本地 1216 > 远端 1199）
          误判成「取不到」跳过——防护对了，但把正常的推送也一起挡住了。"""
        import urllib.request
        import time
        url = 'https://raw.githubusercontent.com/%s/%s/main/%s' % (g.OWNER, g.REPO, remote)
        for i in range(3):
            try:
                req = urllib.request.Request(url, headers={'User-Agent': 'bizradar-push'})
                raw = urllib.request.urlopen(req, timeout=90).read().decode('utf-8', 'ignore')
                s = raw.strip()
                if s.startswith('window.'):
                    s = s[s.index('=') + 1:].strip().rstrip(';')
                return _count_of(json.loads(s))
            except Exception as e:
                print('     · 第 %d/3 次取远端条数失败：%s' % (i + 1, repr(e)[:60]))
                if i < 2:
                    time.sleep(2)
        return -1

    # 取远端每个文件的 blob sha。
    # ⚠ 不要用 /git/trees?recursive=1：本仓库 raw/ 下有上百个大文件（含缓存、验证码图），
    #   整树查询实测会卡住（任务里就是「一行不动、最后超时」，比报错更难查）。
    #
    # ★ 2026-12-01 §5.141 正解：**列目录，不要读文件** ★
    #   踩坑经过：逐个 `/contents/<file>` 取 sha，对 ≥700KB 的文件会 IncompleteRead、
    #   对 1MB+ 的会直接卡满；实测 raw.githubusercontent 下载 invest_zj 两次：
    #   一次 244 秒超时、一次能通——沙箱到 raw 的链路本身极慢且抖动，不是代码问题。
    #   但 **`/contents/tools/raw?ref=main`（目录）只要 2.4 秒**，一次返回全部 50 项的
    #   元数据（含每个文件 blob sha），**不下载任何内容**。快照定位从此不再依赖大文件下载。
    remote_blob, unknown, _dir_err = {}, {}, None
    dinfo, derr = g.api('/contents/tools/raw?ref=main', tok)
    if isinstance(dinfo, list):
        for it in dinfo:
            if it.get('type') == 'file' and it.get('sha'):
                remote_blob[it['name']] = it['sha']
        print('[push_raw] 远端目录快照：%d 个文件（一次列目录，未下载内容）' % len(remote_blob))
    else:
        _dir_err = str(derr)[:80] if derr else '返回值异常'
        print('  ⚠ 列远端目录失败：%s' % _dir_err)

    # 目录没拿到时，退化为逐个查（慢但能用）。仍然遵守 fail-closed。
    if not remote_blob:
        for x in pairs:
            remote = x.split(':', 1)[1]
            info, err = g.api('/contents/%s?ref=main' % remote, tok)
            if info and info.get('sha'):
                remote_blob[remote.split('/', 2)[-1]] = info['sha']
            elif err and '404' not in str(err):
                unknown[remote.split('/', 2)[-1]] = str(err)[:70]
    print('[push_raw] 远端校验就绪：%d/%d 个文件能比对%s' % (
        len([1 for x in pairs if x.split('/')[-1] in remote_blob]), len(pairs),
        ('，%d 个取不到版本将跳过' % len(unknown)) if unknown else ''))

    # 目录列表顺带给出每个文件的 size：白拿的「快照新旧」旁证，不用下载内容。
    remote_size = {}
    if isinstance(dinfo, list):
        for it in dinfo:
            if it.get('type') == 'file' and it.get('size'):
                remote_size[it['name']] = it['size']

    skipped, keep = [], []
    for x in pairs:
        local, remote = x.split(':', 1)
        name = os.path.basename(local)
        rsha = remote_blob.get(name)
        lsha = _blob_sha(local)
        if not rsha:
            # fail-closed：远端版本查不到，就无法判断谁新谁旧 → 不推。
            # 宁可少推一天，也不能再冲掉一次数据（同日已冲两次、两次都已回滚）。
            why = '取不到远端版本，为防覆盖已跳过' if name in unknown else '远端无此文件，为防误建已跳过'
            skipped.append((name, why, 0, 0))
            continue
        if rsha == lsha:
            skipped.append((name, '内容与远端完全一致，无需推送', 0, 0))
            continue
        # 内容不同：判谁新。两条旁证，任一判陈旧就跳过：
        #   ① 大小：本地明显比远端小（< 95%）→ 大概是旧快照，不用下载就能判；
        #   ② 条数：本地条数少于远端 → 明确判陈旧。
        # 为什么不能只比 sha：sha 只说明「不一样」，不说明谁新谁旧（§5.131 本地 raw 是旧快照）。
        lsz = os.path.getsize(local)
        rsz = remote_size.get(name)
        if rsz and lsz < rsz * 0.95:
            skipped.append((name, '本地体积明显小于远端，判为陈旧', lsz, rsz))
            continue
        # 体积相近（0.95~∞）才真数条数：这一步要下载远端文件，实测 45~130 秒，
        # 所以前面的体积判据先把明显更小的挡掉，别把时间浪费在必跳的文件上。
        ln = _items(local)
        rn = _remote_items(remote, tok)
        if rn < 0:
            # 下载失败拿不到远端条数：无法判断谁新谁旧 → fail-closed 跳过。
            # 宁可少推一天（CI 那一轮还会采），也不能再冲掉一次数据。
            skipped.append((name, '取不到远端条数，为防覆盖已跳过', ln, -1))
            continue
        if ln >= 0 and rn > 0 and ln < rn:
            skipped.append((name, '本地条数少于远端，判为陈旧', ln, rn))
            continue
        keep.append(x)
    if skipped:
        print('\n[push_raw] ⚠ 以下文件已跳过（不推）：')
        for n, why, l, r in skipped:
            if '体积' in why:
                extra = '（本地 %.0fKB / 远端 %.0fKB）' % (l / 1024.0, r / 1024.0)
            elif l == 0 and r == 0:
                extra = ''
            else:
                extra = '（本地 %s 条 / 远端 %s）' % (l if l >= 0 else '未知', r if r >= 0 else '未知')
            print('   %-26s %s%s' % (n, why, extra))
        print('   ※ 跳过是保护，不是失败。本地 raw 若比远端旧，请先拉远端最新 raw 再采集')
    if not keep:
        print('[push_raw] 没有可安全推送的文件，已中止')
        return 4
    pairs = keep

    from datetime import datetime, timezone, timedelta
    bj = datetime.now(timezone(timedelta(hours=8)))
    msg = '沙箱采集推送 %s（%d 个文件）' % (bj.strftime('%Y-%m-%d %H:%M'), len(pairs))
    ok = g.push([(a, b) for a, b in (x.split(':', 1) for x in pairs)], msg, tok, dry=dry)
    return 0 if ok else 3


if __name__ == '__main__':
    # 无缓冲输出：进程若被 timeout 掐断，缓冲区里的日志会全部丢失，
    # 任务里就表现成「一行输出没有、退出码 0」——这种静默失败最难查（12-01 踩过）。
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    sys.exit(main(sys.argv[1:]))
