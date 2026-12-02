#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sync_raw.py · 采集前把本地 raw 同步成远端最新（只下变过的文件，并发+校验）

════════════════════════════════════════════════════════════════════════
为什么需要它（2026-12-02 §5.146）
════════════════════════════════════════════════════════════════════════
沙箱本地 raw 是几天前的快照（§5.131），collect_v4.py --merge 是「在本地旧文件上追加」，
所以采完得到的仍是「旧快照 + 今天新增」，推上去就会把远端这期间的新数据冲掉。

push_raw.py 的 fail-closed 能挡住「本地比远端旧」，但代价是**几乎什么都推不上去**
（12-01 实测 11 个文件里只有 1 个能满足条件）。数据不坏，但沙箱等于白干。

正解是采集前先同步：本地 = 远端，再合并今天新增，于是本地一定比远端新，推送才有意义。

════════════════════════════════════════════════════════════════════════
三条设计要点（都是踩坑换来的）
════════════════════════════════════════════════════════════════════════
① **只下变过的文件**：先列目录拿 blob sha（2.4 秒），与本地 sha 比，一致就不下载。
   实测 12 个文件里通常只有 4~6 个不同，能省一半以上时间。
② **并发下载**：沙箱到 raw.githubusercontent 的单文件耗时 40~320 秒随机抖动（§5.142），
   串行 6 个最坏要半小时。并发 6 个，总时间 ≈ 最慢的那个。
③ **校验 sha 才落盘**：下载可能被截断（IncompleteRead），若直接写入本地就把本地也弄坏了。
   先写 .tmp，算 blob sha 与远端比对，一致才 replace 过去。**校验不过就丢弃，保留本地旧文件。**
   这条是底线：宁可本地是旧的，也不能本地是坏的。

用法：
  python3.11 sync_raw.py            # 同步
  python3.11 sync_raw.py --check    # 只看差多少，不下载
"""
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, 'raw')

# 与 push_raw.py 保持同一份白名单，两边不要各自维护
FILES = [
    'jiangsu.json', 'zhejiang.json', 'anhui.json', 'hefei.json', 'shanghai.json',
    'invest_zj.json', 'invest_js.json', 'invest_pick.json',
    'bjx_news.json', 'oversea_flash.json', 'oversea_manual.json',
    'crawl_health.json',
]


def blob_sha(data):
    h = hashlib.sha1()
    h.update(b'blob %d\0' % len(data))
    h.update(data)
    return h.hexdigest()


def local_sha(path):
    if not os.path.isfile(path):
        return None
    return blob_sha(open(path, 'rb').read())


def fetch(name, want_sha, want_size, owner, repo, tries=3):
    """下载单个文件，校验 sha 通过才返回内容。返回 (name, data|None, 说明)。"""
    import time
    import urllib.request
    url = 'https://raw.githubusercontent.com/%s/%s/main/tools/raw/%s' % (owner, repo, name)
    last = ''
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'bizradar-sync'})
            data = urllib.request.urlopen(req, timeout=90).read()
            got = blob_sha(data)
            if got != want_sha:
                # 长度对不上 = 被截断；长度对但 sha 不对 = 内容异常。两种都不可信。
                last = '校验不过（%d 字节，期望 %s）' % (len(data), want_size)
                time.sleep(1)
                continue
            return name, data, 'OK'
        except Exception as e:
            last = repr(e)[:60]
            if i < tries - 1:
                time.sleep(2)
    return name, None, last or '失败'


def count_of(d):
    """数条数。与 push_raw.py 的 _count_of 同一套判据（invest_pick 的列表在 A/B 键里）。"""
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


def local_items(path):
    try:
        return count_of(json.load(open(path, encoding='utf-8')))
    except Exception:
        return -1


def main(argv):
    check_only = '--check' in argv
    sys.path.insert(0, HERE)
    import gh_push_many as g
    tok = g._token()
    if not tok:
        print('[sync_raw] ❌ 取不到 GitHub token')
        return 2

    # ① 列目录（2.4 秒，不下载内容）
    dinfo, derr = g.api('/contents/tools/raw?ref=main', tok)
    if not isinstance(dinfo, list):
        print('[sync_raw] ❌ 列远端目录失败：%s' % (str(derr)[:80]))
        return 2
    remote = {it['name']: it for it in dinfo if it.get('type') == 'file'}

    todo, same, absent = [], [], []
    for n in FILES:
        it = remote.get(n)
        if not it:
            absent.append(n)
            continue
        if local_sha(os.path.join(RAW, n)) == it['sha']:
            same.append(n)
        else:
            todo.append((n, it['sha'], it.get('size') or 0))

    print('[sync_raw] 远端 %d 个 | 本地已最新 %d | 需下载 %d | 远端无 %d'
          % (len(remote), len(same), len(todo), len(absent)))
    for n in same:
        print('   = %s（已最新，跳过）' % n)
    for n, s, sz in todo:
        print('   ↓ %s（%.0f KB）' % (n, sz / 1024.0))
    if check_only:
        print('[sync_raw] --check 模式，未下载')
        return 0
    if not todo:
        print('[sync_raw] 本地已与远端一致，无需同步')
        return 0

    # ② 并发下载（总时间 ≈ 最慢的一个，而不是累加）
    from concurrent.futures import ThreadPoolExecutor
    ok = fail = kept = 0
    with ThreadPoolExecutor(max_workers=min(6, len(todo))) as ex:
        futs = [ex.submit(fetch, n, s, sz, g.OWNER, g.REPO) for n, s, sz in todo]
        for f in futs:
            n, data, why = f.result()
            if not data:
                print('   ✗ %-22s %s（本地旧文件保留，未被污染）' % (n, why))
                fail += 1
                continue
            p = os.path.join(RAW, n)
            # ★ 覆盖前先判「本地是不是其实更新」★
            # 场景：上一轮采集成功但推送失败（网络抖动），本地就比远端多了几条。
            # 此时若照常覆盖，那批采集白干。所以本地条数多于远端时**保留本地、跳过同步**，
            # 交给 push_raw 去推——它才是负责「把本地新数据送出去」的那一环。
            li = local_items(p) if os.path.isfile(p) else -1
            try:
                ri = count_of(json.loads(data.decode('utf-8', 'ignore')))
            except Exception:
                ri = -1
            if li > ri >= 0:
                print('   ↑ %-22s 本地 %d 条 > 远端 %d 条，保留本地（有未推送数据）' % (n, li, ri))
                kept += 1
                continue
            # 覆盖前备份：万一判错，还能找回
            if os.path.isfile(p):
                bakdir = os.path.join(RAW, '.sync-backup')
                os.makedirs(bakdir, exist_ok=True)
                with open(p, 'rb') as fh:
                    old = fh.read()
                with open(os.path.join(bakdir, n), 'wb') as fh:
                    fh.write(old)
            tmp = p + '.tmp'
            with open(tmp, 'wb') as fh:
                fh.write(data)
            os.replace(tmp, p)
            print('   ✓ %-22s %6.0f KB 已更新' % (n, len(data) / 1024.0))
            ok += 1

    print('[sync_raw] 同步完成：更新 %d 个 / 保留本地 %d 个 / 失败 %d 个 / 本已最新 %d 个'
          % (ok, kept, fail, len(same)))
    if kept:
        print('[sync_raw] ↑ 保留的那几个本地比远端多，说明有未推送的采集，接下来 push_raw 会推上去')
    if fail:
        print('[sync_raw] ⚠ 有 %d 个没同步成功，这些文件本次采集后不要推（push_raw 会自动拦住）' % fail)
    return 0


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    sys.exit(main(sys.argv[1:]))
