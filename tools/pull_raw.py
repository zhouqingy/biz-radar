#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pull_raw.py · 把远端 tools/raw/ 的采集数据拉到本地（沙箱采集前必做）

════════════════════════════════════════════════════════════════════════
为什么需要（2026-12-01 §5.138 事故后补）
════════════════════════════════════════════════════════════════════════
沙箱的 raw/ 是几天前的快照（底稿 §5.131 早写过），而 CI 每天在往远端写。
如果不先同步就拿本地旧快照去「采集 + 推送」，会用旧数据把远端较新的覆盖掉。

12-01 真实事故：push_raw.py 第一次真跑，invest_js.json 被删掉 14941 行
（本地 1466 条 vs 远端 2711 条），bjx_news 417 → 771 同样被冲掉。
虽然当场回滚成功（对比差异 0），但这类事故只要发生一次且没发现，就是数据永久丢失。

所以固定流程：**采集前 pull → 采集 → 推送**。
push_raw.py 里还有第二道防护（条数比对，陈旧就跳过），但那是兜底，不该当主防线。

用法：
  python3.11 pull_raw.py             # 拉远端 raw 覆盖本地
  python3.11 pull_raw.py --dry-run   # 只看会拉哪些
"""
import json
import os
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, 'raw')
OWNER, REPO, BRANCH = 'zhouqingy', 'biz-radar', 'main'
API = 'https://api.github.com/repos/%s/%s' % (OWNER, REPO)

# 只拉这些：与 push_raw.py 的白名单一致，避免遍历远端上百个 json 拖到超时。
FILES = [
    'jiangsu.json', 'zhejiang.json', 'anhui.json', 'hefei.json', 'shanghai.json',
    'invest_zj.json', 'invest_js.json', 'invest_pick.json',
    'bjx_news.json', 'oversea_flash.json', 'oversea_manual.json',
    'crawl_health.json',
]


def _token():
    for p in ('/root/.config/bizradar/gh_token',):
        if os.path.isfile(p):
            return open(p).read().strip()
    return os.environ.get('GH_TOKEN', '').strip()


def api(path, tok, timeout=120):
    req = urllib.request.Request(API + path)
    req.add_header('Authorization', 'Bearer ' + tok)
    req.add_header('Accept', 'application/vnd.github+json')
    req.add_header('User-Agent', 'bizradar-pull')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _count(path):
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


def main(argv):
    dry = '--dry-run' in argv
    tok = _token()
    if not tok:
        print('[pull_raw] ❌ 无 token')
        return 2

    # 只处理白名单文件（遍历远端全部 raw 会超时）
    remote = {('tools/raw/' + n): None for n in FILES}
    print('[pull_raw] 待检查 %d 个采集文件' % len(remote))

    got = skipped = 0
    for path in sorted(remote):
        name = os.path.basename(path)
        local = os.path.join(RAW, name)
        # 用 raw.githubusercontent 取内容：无 1MB 限制、不吃 API 限流
        url = 'https://raw.githubusercontent.com/%s/%s/%s/%s' % (OWNER, REPO, BRANCH, path)
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'bizradar-pull'})
            data = urllib.request.urlopen(req, timeout=90).read()
        except Exception as e:
            print('  ⚠ 取失败 %s：%s' % (path, str(e)[:50]))
            continue
        # 本地已有且条数不少于远端 → 不必覆盖（保留本地新采的）
        ln = _count(local) if os.path.isfile(local) else -1
        try:
            _d = json.loads(data.decode('utf-8'))
            if isinstance(_d, list):
                rn = len(_d)
            elif isinstance(_d, dict):
                rn = -1
                for k in ('items', 'records', 'list', 'rows'):
                    if isinstance(_d.get(k), list):
                        rn = len(_d[k]); break
                if rn < 0:
                    rn = 0
            else:
                rn = -1
        except Exception:
            rn = -1
        if ln >= 0 and rn >= 0 and ln >= rn:
            skipped += 1
            continue
        if dry:
            print('  将拉取 %-26s 本地 %5s → 远端 %5s 条' % (name, ln, rn))
        else:
            os.makedirs(RAW, exist_ok=True)
            with open(local, 'wb') as f:
                f.write(data)
            print('  已拉取 %-26s 本地 %5s → 远端 %5s 条' % (name, ln, rn))
        got += 1

    print('[pull_raw] %s：拉取 %d 个，跳过 %d 个（本地已不旧于远端）'
          % ('预演' if dry else '完成', got, skipped))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
