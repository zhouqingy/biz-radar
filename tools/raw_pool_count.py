#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""raw_pool_count.py · 统计 raw 池总条数（只读，不落盘）

════════════════════════════════════════════════════════════════════════
为什么需要这个脚本（2026-11-30 §5.129，用户拍板 B 方案）
════════════════════════════════════════════════════════════════════════
采集主责 2026-11-21 已移交沙箱（底稿 §5.90），CI 侧降为兜底。浙江/合肥/安庆
长期拒 GHA 出口 IP（浙江返回 attack.jinxibei.com 劫持页、合肥/安庆 403），
于是 CI 每天「整站失败 >= 3 且新增 0」，旧闸门每天判红，「更新失败」这四
个字彻底失去信息量。

B 方案要求区分「CI 被拒但沙箱补上了」与「两边都空、数据真停了」。判据用
**raw 池条数净增量**：
  · CI 采集前先跑一次本脚本，记下基线；
  · CI 自己采完再跑一次，差值 = 本轮 raw 池净增（含沙箱 14:00 代采推上来的）；
  · 差值 > 0 → 今天有人捞到东西，CI 被拒不算实质失效。

放在独立文件而不是塞进 workflow 的 heredoc：heredoc 与 YAML block scalar
冲突会直接把 daily.yml 解析搞坏（试过一次，PyYAML 直接报 ScannerError）。

用法：
  python3.11 raw_pool_count.py            # 打印总条数
  python3.11 raw_pool_count.py --detail   # 另打印来源最多的前 5 个文件
"""
import glob
import json
import os
import sys


def count_file(path):
    """单个 raw 文件的条数。认 list 本身，或 dict 里常见的列表键。"""
    try:
        d = json.load(open(path, encoding='utf-8'))
    except Exception:
        return 0
    if isinstance(d, list):
        return len(d)
    if isinstance(d, dict):
        # 按优先级找第一个列表键：items(速览/情报) / records / list / rows
        for k in ('items', 'records', 'list', 'rows'):
            v = d.get(k)
            if isinstance(v, list):
                return len(v)
    return 0


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'raw')
    total = 0
    hits = []
    for p in glob.glob(os.path.join(root, '*.json')):
        c = count_file(p)
        if c:
            total += c
            hits.append((c, os.path.basename(p)))
    print(total)
    if '--detail' in argv:
        hits.sort(reverse=True)
        print('--- 来源前 5 ---', file=sys.stderr)
        for c, n in hits[:5]:
            print('  %6d  %s' % (c, n), file=sys.stderr)
        print('  合计 %d 条 / %d 个文件' % (total, len(hits)), file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
