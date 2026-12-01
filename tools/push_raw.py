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

    def _items(path):
        """粗统计条数：顶层 list 用 len，dict 找常见列表键。解析失败返回 -1。"""
        try:
            d = json.load(open(path, encoding='utf-8'))
        except Exception:
            return -1
        if isinstance(d, list):
            return len(d)
        if isinstance(d, dict):
            for k in ('items', 'records', 'list', 'rows'):
                if isinstance(d.get(k), list):
                    return len(d[k])
            return 0
        return -1

    def _remote_items(remote, tok):
        """取远端文件条数。用 raw.githubusercontent（不走 API 限流、无 1MB 限制）。
        取不到返回 -1（表示「无法判断」，此时不拦截——避免因网络问题把该推的也挡了）。"""
        try:
            import urllib.request
            url = 'https://raw.githubusercontent.com/%s/%s/main/%s' % (g.OWNER, g.REPO, remote)
            req = urllib.request.Request(url, headers={'User-Agent': 'bizradar-push'})
            raw = urllib.request.urlopen(req, timeout=90).read().decode('utf-8', 'ignore')
            s = raw.strip()
            if s.startswith('window.'):
                s = s[s.index('=') + 1:].strip().rstrip(';')
            d = json.loads(s)
            if isinstance(d, list):
                return len(d)
            if isinstance(d, dict):
                for k in ('items', 'records', 'list', 'rows'):
                    if isinstance(d.get(k), list):
                        return len(d[k])
                return 0
        except Exception:
            return -1
        return -1

    # 一次性取远端整树，比逐个 Contents 请求快且不受 1MB 限制
    head, _ = g.api('/git/ref/heads/main', tok)
    remote_blob = {}
    if head:
        ct, _ = g.api('/git/commits/' + head['object']['sha'], tok)
        if ct:
            tr, _ = g.api('/git/trees/%s?recursive=1' % ct['tree']['sha'], tok)
            if tr:
                remote_blob = {x['path']: x['sha'] for x in tr.get('tree', []) if x.get('type') == 'blob'}
    if not remote_blob:
        print('[push_raw] ⚠ 取不到远端树，无法做陈旧校验。为安全起见中止（请检查网络/token）')
        return 5

    skipped, keep = [], []
    for x in pairs:
        local, remote = x.split(':', 1)
        rsha = remote_blob.get(remote)
        lsha = _blob_sha(local)
        if rsha and rsha == lsha:
            skipped.append((os.path.basename(local), '内容与远端完全一致，无需推送', 0, 0))
            continue
        if rsha:
            # 内容不同：比条数。本地条数明显少于远端 → 判陈旧，跳过不推。
            # 为什么必须比条数而不只比 sha：sha 只说明「不一样」，不说明谁新谁旧。
            # 沙箱本地 raw 常是几天前的快照（§5.131），直接推会把远端较新的数据冲掉。
            ln = _items(local)
            rn = _remote_items(remote, tok)
            if ln >= 0 and rn > 0 and ln < rn:
                skipped.append((os.path.basename(local), '本地条数少于远端，判为陈旧', ln, rn))
                continue
        keep.append(x)
    if skipped:
        print('\n[push_raw] ⚠ 以下文件已跳过（不推）：')
        for n, why, l, r in skipped:
            extra = '' if l == 0 and r == 0 else '（本地 %s / 远端 %s 条）' % (l, r)
            print('   %-26s %s%s' % (n, why, extra))
        print('   ※ 本地 raw 若比远端旧，请先拉远端最新 raw 再采集，否则会把较新数据覆盖回旧版')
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
    sys.exit(main(sys.argv[1:]))
