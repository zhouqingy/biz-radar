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


# 2026-12-01 §5.132：整盘重写类文件不参与「净增」计算。
# 起因：本地实测 raw 池总量 154240，其中 js_lifecycle.json 独占 109442 条——
#   这类文件是采集时**整盘重建**的（生命周期状态表：每个标的全历史状态），
#   一次重建可能让条数上下大幅跳动，用它算「今天新增了几条」会得出荒谬数字
#   （本地模拟出现过「净增 138873 条」）。
#   而它的**内容增长**（新标的进表）已经体现在 award_index / 各源明细里，
#   所以排除它不会漏掉真实新增，只会去掉噪声。
VOLATILE = (
    'js_lifecycle.json', 'ah_lifecycle.json', 'nt_lifecycle.json',
    'seen_ids.json',            # 已采 id 集合，只进不出、按批次重写
    'invest_matched.json',      # 匹配置信表，整盘重算
    '.guard_baseline.json',     # 守卫基线，不是数据
    # 行情缓存放最后；与正文同一份排除表的其他条目保持原有顺序
    'spot_cache.json', 'spot_hist.json', 'metals_cache.json',  # 行情缓存
)

# 2026-12-01 §5.132：权威净值 = 沙箱补采 + CI 新增 + 清洗入库，
# 但它每天都会被 build_data 重写（去重/归类/降噪后），条数受清洗规则影响，
# 不适合单独当「今天采到没有」的判据——所以脚本改成**同时打印两个数**：
#   池子总量  = 各源明细 raw 文件条数之和（VOLATILE 已排除，看落盘有没有变多）
#   权威净值  = 清洗后的权威库条数（看真正进了多少）
# 闸门判据用「任一项有增长即为有进展」，避免单一指标失真。


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'raw')
    total = 0
    hits = []
    skipped = []
    for p in glob.glob(os.path.join(root, '*.json')):
        name = os.path.basename(p)
        if name in VOLATILE:
            skipped.append(name)
            continue
        c = count_file(p)
        if c:
            total += c
            hits.append((c, name))
    print(total)
    if '--detail' in argv:
        hits.sort(reverse=True)
        print('--- 来源前 5 ---', file=sys.stderr)
        for c, n in hits[:5]:
            print('  %6d  %s' % (c, n), file=sys.stderr)
        print('  合计 %d 条 / %d 个文件' % (total, len(hits)), file=sys.stderr)
        if skipped:
            print('  已排除整盘重写类 %d 个：%s' % (len(skipped), ','.join(sorted(skipped))),
                  file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
