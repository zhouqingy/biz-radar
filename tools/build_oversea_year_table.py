#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成《海外市场信息收集情况·年终汇总表》

数据源（不新增、不猜测、不编造）：
  raw/oversea_flash.json  167 条结构化快讯（2026-10-19 ~ 2026-12-11）
  raw/oversea_extra.json   20 条深度补录（企业级，含 SWRO / 余热 / 配套电站）

分类口径（写死在脚本里，便于复核）：
  ① 已完成/已结束：项目本身已建成/投运/投产/签约落地/交割完成
  ② 仍有参与机会：尚在规划、招标、在建、融资关闭前、或已投运但存在
     配套缺口（缺电、缺水、改造、扩建）——即我方还能切入的时点
  ③ 不计入机会池：与主业无关（轮胎、汽车、消费电子、陶瓷、电池材料等）
     或纯政策/资本市场动态

每条都保留 source_url / source_name / date，信息缺什么就写「待补充」。
"""
import json
import os
import re
from collections import Counter, OrderedDict

ROOT = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(ROOT, 'raw')
OUT_MD = os.path.join(ROOT, '_oversea_year_table.md')
OUT_JSON = os.path.join(ROOT, '_oversea_year_table.json')


# ── 业务相关度：只看「这块地/这个厂要不要用电用热用水」 ──────────────
# 我们的活：业主是有色金属/钢铁/水泥/化工/数据中心/园区，要自备电站、
# 余热发电、热电联产、海水淡化、垃圾焚烧发电、电网配套。
CORE_W = {
    '电力能源': ['电厂', '电站', '发电', '燃机', '燃气', '余热', '热电', '锅炉', '汽轮',
                 '装机', 'MW', '兆瓦', '输变电', '变电站', '电网', '电力', '供电', '用电'],
    '有色冶炼': ['氧化铝', '电解铝', '铝土', '镍', '铜', '钴', '锌', '锰', '锂', '锑',
                 '冶炼', '精矿', '冰镍', '镍铁'],
    '钢铁': ['钢铁', '钢厂', '轧钢', '炼钢', '高炉', '焦炉', '电弧炉'],
    '水泥建材': ['水泥', '熟料', '粉磨', '窑'],
    '化工化肥': ['烧碱', '氯碱', '化肥', '磷化工', '钾盐', '聚乙烯', '聚酯', '化纤',
                 '化工', '除草剂', '硫磺', '硫酸'],
    '数据中心': ['数据中心', '算力', 'IDC', 'AIDC', '智算', '液冷'],
    '水务环保': ['海水淡化', '淡化', 'SWRO', '污水', '废水', '垃圾焚烧', '垃圾发电',
                 '固废', '供水'],
}
# 与主业无关的行业（只用于「不计入机会池」判定，不删除原文）
OFF_TOPIC = ['轮胎', '汽车', '重卡', '电动车工厂', '新能源重卡', '电池厂', '电池工厂',
             '陶瓷', '包装', '保障房', '营地', '铁路运量', '螺旋焊管', '增材', '轮胎基地',
             'NAND', 'Solidigm']
# 「已完成/已结束」信号
DONE_W = ['投产', '投运', '并网', '建成', '落成', '完工', '交割', '移交', '满产',
          '首台机组并网', '全部投产', '启动成功', '出厂验收', '封顶', '吊装完成',
          '定子吊装完成', '受电成功', '签约', '签署', '中标', '获合同', '签订',
          '奠基', '开工', '启动']
# 「仍有参与机会」信号
OPEN_W = ['招标', '拟建', '规划', '计划', '融资', 'FEED', '意向', '洽谈', '磋商',
          '扩容', '扩产', '二期', '三期', '改造', '拟投', '拟在', '拟扩', '待定',
          '在建', '施工', '审批', '缺口', '拟招标', '争取', '框架']
# 纯政策/资本市场，不落项目
POLICY_W = ['政策', '新规', '监管', '法律', '许可收益', '研报', '成绩单', '如何',
            '怎么', '解读', '市场应该怎么', '版图', '排名', '投资环境', '股东批准',
            '外部投资']

COUNTRY = OrderedDict([
    ('印尼', '印度尼西亚'), ('越南', '越南'), ('马来', '马来西亚'), ('泰国', '泰国'),
    ('柬埔寨', '柬埔寨'), ('老挝', '老挝'), ('新加坡', '新加坡'), ('菲律宾', '菲律宾'),
    ('沙特', '沙特阿拉伯'), ('阿联酋', '阿联酋'), ('迪拜', '阿联酋'), ('沙迦', '阿联酋'),
    ('科威特', '科威特'), ('卡塔尔', '卡塔尔'), ('伊朗', '伊朗'), ('约旦', '约旦'),
    ('以色列', '以色列'), ('伊拉克', '伊拉克'), ('也门', '也门'), ('阿曼', '阿曼'),
    ('埃及', '埃及'), ('阿尔及利亚', '阿尔及利亚'), ('摩洛哥', '摩洛哥'),
    ('几内亚', '几内亚'), ('尼日利亚', '尼日利亚'), ('加纳', '加纳'),
    ('肯尼亚', '肯尼亚'), ('坦桑尼亚', '坦桑尼亚'), ('赞比亚', '赞比亚'),
    ('津巴布韦', '津巴布韦'), ('莫桑比克', '莫桑比克'), ('南非', '南非'),
    ('安哥拉', '安哥拉'), ('刚果', '刚果（金）/刚果（布）'), ('加蓬', '加蓬'),
    ('喀麦隆', '喀麦隆'), ('利比里亚', '利比里亚'), ('厄立特里亚', '厄立特里亚'),
    ('埃塞俄比亚', '埃塞俄比亚'), ('哈萨克', '哈萨克斯坦'), ('乌兹别克', '乌兹别克斯坦'),
    ('吉尔吉斯', '吉尔吉斯斯坦'), ('塔吉克', '塔吉克斯坦'), ('土库曼', '土库曼斯坦'),
    ('俄罗斯', '俄罗斯'), ('俄气', '俄罗斯'), ('乌克兰', '乌克兰'),
    ('塞尔维亚', '塞尔维亚'), ('克罗地亚', '克罗地亚'), ('冰岛', '冰岛'),
    ('爱尔兰', '爱尔兰'), ('意大利', '意大利'), ('德国', '德国'), ('德国RWE', '德国'),
    ('东欧', '东欧'), ('巴西', '巴西'), ('阿根廷', '阿根廷'), ('哥伦比亚', '哥伦比亚'),
    ('哥斯达黎加', '哥斯达黎加'), ('智利', '智利'), ('秘鲁', '秘鲁'),
    ('美国', '美国'), ('加州', '美国'), ('澳大利亚', '澳大利亚'), ('新西兰', '新西兰'),
    ('日本', '日本'), ('韩国', '韩国'), ('印度', '印度'), ('比什凯克', '吉尔吉斯斯坦'),
    ('巴基斯坦', '巴基斯坦'), ('孟加拉', '孟加拉国'), ('缅甸', '缅甸'),
    ('马尔代夫', '马尔代夫'), ('纳米比亚', '纳米比亚'), ('尼泊尔', '尼泊尔'),
    ('巴淡', '印度尼西亚'), ('尼日利亚', '尼日利亚'),
])


def country_of(text):
    for k, v in COUNTRY.items():
        if k in text:
            return v
    return '待补充'


def industry_of(text):
    hits = []
    for grp, words in CORE_W.items():
        if any(w in text for w in words):
            hits.append(grp)
    return '、'.join(hits) if hits else '待补充'


def classify(text):
    """→ (类别, 判定依据)"""
    done = [w for w in DONE_W if w in text]
    openw = [w for w in OPEN_W if w in text]
    policy = [w for w in POLICY_W if w in text]
    off = [w for w in OFF_TOPIC if w in text]
    if off and not any(w in text for w in ('电厂', '电站', '海水淡化', '余热')):
        return '不计入机会池', '主业无关（%s）' % '、'.join(off[:2])
    # 有「拟/规划/招标/融资/扩产/缺口」等前瞻词 → 机会池
    if openw and not any(w in text for w in ('全部投产', '满产', '完工')):
        return '仍有参与机会', '前瞻信号（%s）' % '、'.join(openw[:3])
    if done:
        return '已完成/已结束', '进展信号（%s）' % '、'.join(done[:3])
    if policy:
        return '不计入机会池', '政策/市场动态（%s）' % '、'.join(policy[:2])
    return '仍有参与机会', '待补充（进展不明）'


def load():
    flash = json.load(open(os.path.join(RAW, 'oversea_flash.json'), encoding='utf-8'))
    items = flash['items']
    extra = json.load(open(os.path.join(RAW, 'oversea_extra.json'), encoding='utf-8'))
    return items, extra, flash


def main():
    items, extra, flash = load()
    rows = []
    for it in items:
        title = (it.get('title') or '').strip()
        summ = (it.get('summary') or '').strip()
        text = title + ' ' + summ
        cat, why = classify(text)
        rows.append({
            'name': title,
            'country': country_of(text),
            'industry': industry_of(text),
            'status': it.get('tierwhy') or '待补充',
            'key': (summ[:160] + '…') if summ else '待补充',
            'opp': '待补充',
            'src': it.get('src') or '待补充',
            'date': it.get('date') or '待补充',
            'url': it.get('url') or '',
            'next': '待补充',
            'cat': cat,
            'why': why,
            'kind': '快讯',
        })
    for x in extra:
        text = ' '.join(str(x.get(k) or '') for k in ('name', 'title', 'desc', 'tag'))
        cat, why = classify(text)
        rows.append({
            'name': x.get('title') or x.get('name'),
            'country': country_of(text),
            'industry': x.get('grp') or industry_of(text),
            'status': x.get('tag') or '待补充',
            'key': (x.get('desc') or '')[:200] + ('…' if len(x.get('desc') or '') > 200 else ''),
            'opp': '待补充',
            'src': '深度补录（%s）' % (x.get('name') or ''),
            'date': x.get('date') or '待补充',
            'url': x.get('url') or '',
            'next': '待补充',
            'cat': cat,
            'why': why,
            'kind': '深度',
        })
    print('总条数', len(rows))
    print(Counter(r['cat'] for r in rows))
    print(Counter(r['country'] for r in rows).most_common(12))
    json.dump(rows, open(OUT_JSON, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    return rows


if __name__ == '__main__':
    main()
