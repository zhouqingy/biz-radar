#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""推送前的「并集合并」：本地分省主库 ∪ 远端分省主库，谁都不丢。

背景（2026-12-07 §5.168）：
  build_data.py 读的是 raw/{jiangsu,zhejiang,anhui,shanghai}.json 这四个**分省主库**。
  CI 每轮 collect_v4.py --merge 会把新采的并进去，再全量重建、推 data*.js；
  沙盒这边手动补采也写同样四个文件。两边各写各的，于是：

    · 直接推本地版 → 覆盖远端，丢掉「CI 采到、沙盒没采到」的条目（实测浙江 2 条）；
    · 不推本地版   → CI 下次重建读远端旧版，丢掉「沙盒采到、CI 没采到」的条目（实测浙江 72 条）。

  正确做法只有一种：**先把两边并集起来，再推**。本脚本就干这一件事。
  去重键取 (标题, 日期) —— 与 collect_v4.merge() 一致，不另造口径。

用法：
  python3.11 push_union.py --dry     # 只报告并集结果，不推送
  python3.11 push_union.py           # 并集 + 推送分省库与 data*.js
"""
import argparse
import json
import os
import subprocess
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, 'raw')
TOKEN = '/root/.config/bizradar/gh_token'
REPO = 'zhouqingy/biz-radar'
PROVS = ['jiangsu', 'zhejiang', 'anhui', 'shanghai']

sys.path.insert(0, HERE)
from preflight import require_briefing
require_briefing('push_union.py')


def remote_json(path):
    """读远端文件。大文件（anhui 350KB+）偶发 IncompleteRead，重试 3 次再退回 base64 接口。"""
    import base64
    import time
    tok = open(TOKEN).read().strip()
    url = f'https://api.github.com/repos/{REPO}/contents/{path}?ref=main'
    last = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={
                'Authorization': 'Bearer ' + tok,
                'Accept': 'application/vnd.github.raw',
            })
            with urllib.request.urlopen(req, timeout=180) as resp:
                return json.loads(resp.read().decode('utf-8'))
        except Exception as exc:          # IncompleteRead / 连接重置
            last = exc
            time.sleep(2)
    try:
        req = urllib.request.Request(url, headers={
            'Authorization': 'Bearer ' + tok,
            'Accept': 'application/vnd.github+json',
        })
        with urllib.request.urlopen(req, timeout=180) as resp:
            payload = json.load(resp)
        return json.loads(base64.b64decode(payload['content']).decode('utf-8'))
    except Exception as exc:
        raise last or exc


def as_list(obj):
    if isinstance(obj, dict):
        return obj.get('items') or []
    return obj or []


def key_of(row):
    t = ''.join((row.get('t') or '').split())
    d = (row.get('d') or '')[:10]
    return (t, d)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='只报告，不写文件不推送')
    args = ap.parse_args()

    merged_files = []
    total_added = 0
    for prov in PROVS:
        lp = os.path.join(RAW, prov + '.json')
        if not os.path.isfile(lp):
            print(f'{prov}.json 本地缺失，跳过')
            continue
        local = as_list(json.load(open(lp, encoding='utf-8')))
        try:
            remote = as_list(remote_json(f'tools/raw/{prov}.json'))
        except Exception as exc:
            print(f'{prov}.json 远端读取失败（{exc}）→ 为安全起见不合并这一份')
            continue

        lk = {key_of(x) for x in local}
        rk = {key_of(x) for x in remote}
        only_local = lk - rk
        only_remote = rk - lk

        # 并集：以本地为底，补进远端独有
        merged = list(local)
        for x in remote:
            if key_of(x) not in lk:
                merged.append(x)
        added = len(only_remote)
        total_added += added
        print(f'{prov:10s} 本地 {len(local):5d} + 远端独有 {only_remote and added or 0:3d} '
              f'→ 并集 {len(merged):5d}   （仅本地 {len(only_local)}，仅远端 {added}）')

        if not args.dry:
            json.dump(merged, open(lp, 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
            merged_files.append(lp)

    if args.dry:
        print('\n[dry] 未写文件、未推送')
        return 0

    print(f'\n并集完成：补进远端独有 {total_added} 条')
    if not merged_files:
        print('没有可推送的分省库')
        return 0

    pairs = [f'{p}:tools/raw/{os.path.basename(p)}' for p in merged_files]
    for f in ['data.items.js', 'data.chunk-lead.js', 'data.chunk-rest.js',
              'data.core.js', 'data.changes.js']:
        local = os.path.join(HERE, '..', 'biz-radar', f)
        if os.path.isfile(local):
            pairs.append(f'{local}:{f}')

    cmd = [sys.executable, os.path.join(HERE, 'gh_push_many.py'),
           '并集推送：分省主库 ∪ data 包（防双向覆盖）'] + pairs
    print('推送', len(pairs), '个文件')
    return subprocess.call(cmd, cwd=HERE)


if __name__ == '__main__':
    sys.exit(main())
