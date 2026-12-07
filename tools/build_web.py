# -*- coding: utf-8 -*-
"""生成前端数据包 data.js"""
import json, os, re, random, datetime, math
import datetime as dt
import sys
from collections import Counter, defaultdict

# 2026-11-05 用户要求：任何 AI / 脚本开工前必须先把《00-公司业务口径.md》读一遍，
# 没搞清「我们是做什么的」就做数据识别 / 筛选 / 入库 = 污染数据库。
# 这里只做校验与口径摘要打印，不改任何过滤逻辑。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from preflight import require_briefing
require_briefing('build_web.py')

ROOT = os.path.dirname(os.path.abspath(__file__))
# 输出去向。三种环境都要能跑：
#   · 本地沙箱        → /workspace/biz-radar
#   · GitHub Actions  → workflow 里设了 BIZ_OUT=${{ github.workspace }}
#   · 别的机器        → 脚本上一级目录
# ⚠ 这里原来是写死的 OUT = '/workspace/biz-radar'。
#   Actions runner 上没有 /workspace 目录、也没权限建，于是
#   os.makedirs 直接 PermissionError: [Errno 13] Permission denied: '/workspace'，
#   整个「4) 重建数据」步骤挂掉——运行 #3 就是这么失败的。
#   讽刺的是 workflow 里 BIZ_OUT 一直设着，只是脚本没读它。
OUT = (os.environ.get('BIZ_OUT')
       or ('/workspace/biz-radar' if os.path.isdir('/workspace/biz-radar')
           else os.path.dirname(ROOT)))
os.makedirs(OUT, exist_ok=True)

D = json.load(open(os.path.join(ROOT, 'merged.json'), encoding='utf-8'))

# ── 业务分层与门槛（2026-11-05 第三轮更新）────────────────────────────────
# 用户原话：「正常情况我们是跟踪1亿以上，但是你要是觉得关联性特别大也算上」
#          「有色冶炼供能一级大半合同额来自于此」
#          「先按照金额呗，一个亿呗。无金额的就放到那种不怎么关注的里面吧」（11-05）
# 定义全在 seg_biz.py，判定全在 seg_match.py，这里只调用。
# ⚠ 关注档 w 的门槛已简化为纯金额 ≥1 亿（BR.AMT_FOCUS_MIN_YI / focus_of）；
#   旧三段式（0.3~1 亿双命中、A/B 级兜底）11-05 第三轮废弃，见 is_watch()。
# 业务分层短码 → 中文名。必须与 index.html 的 SEG_NAME 完全一致，
# 否则 meta 里的分类标签在前端查不到名字（2026-11-04 踩过）。
SEG_CN = {
    'youse': '有色冶炼供能', 'steelgas': '钢铁煤气发电', 'wasteheat': '余热余压利用',
    'cogen': '热电联产·集中供热', 'chemheat': '化工余热回收',
    'selfplant': '自备电厂·能源站', 'datactr': '数据中心供能', 'wte': '垃圾焚烧发电',
    'soil': '土壤与场地修复', 'zero': '废水零排放', 'sewage': '市政污水',
    'oversea': '中资出海能源岛', 'other': '其他',
}

import seg_biz as SB
import seg_match as SM
import biz_rules as BR   # 2026-10-23：全链路唯一规则源，找商机严筛口径从这来

# ---- 死链标记（2026-10-21） ----
# 用户反馈「宝山那个项目还是跳转不了」。根因不是链接写错，是采集源本身是空壳站：
# 知了标讯 / 谛听招标网 / 千里马 / 必联网 详情页返回 200 + 13 字节空白，或要登录。
# probe_deadlinks.py 探出来的结果在这里挂到记录上，前端据此把「原文」降级成
# 「原文可能打不开 + 用标题搜」，不再让人点进白屏。
_LH_PATH = os.path.join(ROOT, 'raw', 'link_health.json')
LINKBAD = {}
if os.path.exists(_LH_PATH):
    _lh = json.load(open(_LH_PATH, encoding='utf-8')).get('items', {})
    LINKBAD = {u: v for u, v in _lh.items() if not v.get('ok')}
    print('[死链] %d 条链接不可直达，前端会降级展示' % len(LINKBAD))
else:
    print('[死链] 未找到 link_health.json，跳过（先跑 probe_deadlinks.py）')

# ---- 中标单位回填（2026-10-21） ----
# mine_notice.py 把公告正文里的「中标人：XXX」抠出来落到 raw/notice_extra.json，
# 但一直没人并回主数据。结果：648 条中标类记录里 394 条 win 字段是空的，
# 「已出结果」档点开一片「中标情况：未公示」——等于白给。
# 这里按 url 对齐，只填空值，不动已有内容。
_NE_PATH = os.path.join(ROOT, 'raw', 'notice_extra.json')
if os.path.exists(_NE_PATH):
    _ne = json.load(open(_NE_PATH, encoding='utf-8')).get('items', {})
    _filled = 0
    for _r in D:
        if (_r.get('win') or '').strip():
            continue
        _e = _ne.get(_r.get('url') or '')
        if not _e:
            continue
        _w = (_e.get('win') or '').strip()
        if len(_w) >= 4:
            _r['win'] = _w
            _filled += 1
        # 联系人/电话也是公告里最有用的两栏，顺手挂上（前端没展示就不占体积）
        if _e.get('contact') and not _r.get('contact'):
            _r['contact'] = _e['contact']
        if _e.get('phone') and not _r.get('phone'):
            _r['phone'] = _e['phone']
    print('[中标回填] notice_extra 补上 %d 条中标单位' % _filled)

IND = json.load(open(os.path.join(ROOT, 'raw', 'industry.json'), encoding='utf-8'))

# ── §5.79（2026-11-20 用户裁决）：行业动态池去「企业工程进展 + 市场数据播报」──
# 「华东院总承包…1号锅炉首根大板梁顺利吊装」这类竞对工程节点不是政策/行业情报，
# 「GEM 上半年投运 30GW」这类数据播报也不是。此处组一层标题排除，digest.json 存量已手删。
PROG_DROP_KW = ('大板梁', '首吊', '水压试验', '筒壁', '吊装', '钢架顺利', '桩基',
                '开钻', '试车成功', '施工到顶', '受热面', '转轮吊装', '全球能源监测',
                '全国能源形势')
def _prog_drop(x):
    t = x.get('title') or x.get('t') or ''
    return any(k in t for k in PROG_DROP_KW)
try:
    _it = IND.get('trends') or IND.get('items') or []
    _n0 = len(_it)
    IND = {**IND, 'trends': [x for x in _it if not _prog_drop(x)],
           'items': [x for x in (IND.get('items') or []) if not _prog_drop(x)]} \
        if isinstance(IND, dict) else [x for x in IND if not _prog_drop(x)]
    print('行业动态去工程进展/数据播报 %d 条' % (_n0 - len(IND.get('trends') or IND.get('items') or [])))
except Exception as _e:
    print('[WARN] 工程进展过滤跳过：', _e)

AB = json.load(open(os.path.join(ROOT, 'raw', 'clients_abroad.json'), encoding='utf-8'))
AB2_PATH = os.path.join(ROOT, 'raw', 'clients_abroad2.json')
AB2 = json.load(open(AB2_PATH, encoding='utf-8')) if os.path.exists(AB2_PATH) else {'clients': []}
# 人工补录的海外动态（三行业增量 + 巴淡岛这批）。这里先加载一份，
# 一是给客户卡挂载用（按 name 匹配），二是后面并入海外动态列表。
# 注意：读一次、用两处，别再各自 json.load 一遍——两处读的时点不同，
# 一旦中间被别的逻辑改过，两处就会不一致（这个坑在 digest 上踩过）。
_EXTRA_PATH = os.path.join(ROOT, 'raw', 'oversea_extra.json')
try:
    _EXTRA = json.load(open(_EXTRA_PATH, encoding='utf-8'))
    _EXTRA = _EXTRA.get('items', _EXTRA) if isinstance(_EXTRA, dict) else _EXTRA
except Exception:
    _EXTRA = []
# 按客户名建索引，客户循环里 O(1) 取，不用每次遍历
_EXTRABY = {}
for _x in _EXTRA:
    _EXTRABY.setdefault((_x.get('name') or '').strip(), []).append(_x)
# 再按「标题前 40 字」建一个反向索引，专门用来给扁平列表补 cutWhy。
# 扁平列表里同一条目可能来自客户卡（abroad）而不带 cutWhy，
# 靠标题回查人工补录那份，就能把人工写的那句话捞回来。
# 2026-10-22 补：clients_abroad.json 的 items 里也带 cut/cutWhy（seed_cutwhy.py 写的），
#   这份是海外动态的大头（57 条 vs extra 的 20 条），必须一起进索引，
#   否则桐昆、海亮这两条永远补不到说明——它们只存在于 clients_abroad。
def _feed_why(d):
    cl = d.get('clients') if isinstance(d, dict) else None
    arrs = [c.get('items') or [] for c in cl] if isinstance(cl, list) else \
           [d.get('items', d) if isinstance(d, dict) else d]
    for arr in arrs:
        if not isinstance(arr, list):
            continue
        for x in arr:
            if not isinstance(x, dict) or not x.get('cutWhy'):
                continue
            _t = (x.get('title') or '')[:40]
            if _t:
                _EXTRABY_WHY.setdefault(_t, x['cutWhy'])


_EXTRABY_WHY = {}
for _x in _EXTRA:
    _t = (_x.get('title') or '')[:40]
    if _t and _x.get('cutWhy'):
        _EXTRABY_WHY[_t] = _x['cutWhy']
try:
    _feed_why(json.load(open(os.path.join(ROOT, 'raw', 'clients_abroad.json'), encoding='utf-8')))
except Exception as _e:
    print('[WARN] clients_abroad 的 cutWhy 未建索引：%s' % _e)
PT_PATH = os.path.join(ROOT, 'raw', 'partners.json')
PARTNERS = json.load(open(PT_PATH, encoding='utf-8')) if os.path.exists(PT_PATH) else []

# 行业分组：钢铁 / 有色 / 化工化纤 / 水泥建材 / 其他制造
# ── 海外机会客户名单（2026-10-21 用户确认口径）─────────────────────────
# 用户原话：「我们的海外是，中国企业（江浙沪皖）去海外建造电厂，所以叫海外」
#          「海外板块的地域范围江浙沪皖优先，外地大厂也算」
#          「海外的数据中心、水泥这类也是能源大户也可以算在里面」
#
# 名单维护在 oversea_clients.py（70 家 / 7 个行业 / pri=1 江浙沪皖 48 家、pri=2 外地 22 家）。
# 这里不再硬编码，避免两处名单打架。
import oversea_clients as OC

GROUP = {}
for _c in OC.ALL:
    GROUP[_c['kw']] = _c['grp']

CLIENTS = [c['name'] for c in OC.ALL]
_CMAP = {c['name']: c for c in OC.ALL}

# 精简明细记录
def infer_ind(r):
    t = r['t'] + ' ' + (r['buyer'] or '') + ' ' + (r['snip'] or '')
    if re.search(r'钢|铁矿|焦化|烧结|高炉|转炉|炼钢|轧|不锈钢|带钢|冶金', t): return '钢铁'
    if re.search(r'铝|铜|镍|钴|锌|铅|硅|氧化铝|电解|有色|冶炼|金属|锂', t): return '有色'
    if re.search(r'水泥|玻璃|陶瓷|建材|混凝土|耐材', t): return '水泥建材'
    if re.search(r'化工|化学|石化|炼化|树脂|橡胶|聚酯|化纤|甲醇|乙烯|烃|苯|酯|胺|酸|碱|油气|石油', t): return '化工'
    if re.search(r'电厂|发电|电力|电网|储能电站|供电|电源|核电|风电', t): return '电力'
    if re.search(r'市政|污水|供水|环境|园林|环卫|河道|管廊|城投|城建|建设中心|小镇|乡村', t): return '市政'
    return '其他'

# ---- 有色金属期货价格（每次构建时抓取实时价；失败则回退上次成功快照）----
import urllib.request, time
RAW = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'raw')
METALS_CACHE = os.path.join(RAW, 'metals_cache.json')
def fetch_metals():
    # grp 分组（2026-11-18 用户拍板扩品种）：右栏按 有色/黑色系/能源/光伏/酸化工 分组渲染。
    # 酸化工两个现货品种由 spot_100ppi.py 提供（生意社基准价），这里只列期货。
    cfg = [('CU','沪铜','元/吨','有色','电缆/电机/变压器成本直接项，是项目造价与报价的风向标'),
           ('AL','沪铝','元/吨','有色','电解铝新扩建（几内亚-印尼-新疆线）是自备电厂+余热利用大单来源'),
           ('ZN','沪锌','元/吨','有色','镀锌与压铸需求指标，锌价走强反映有色冶炼扩产意愿'),
           ('PB','沪铅','元/吨','有色','铅酸储能与冶炼景气参考，关注再生铅配套环保需求'),
           ('NI','沪镍','元/吨','有色','镍价走强 → 印尼/非洲镍冶炼扩产，海外用能需求 ↑；下跌则关注客户资本开支收缩'),
           ('SN','沪锡','元/吨','有色','焊料与高端制造用锡，价高代表电子/半导体链景气'),
           ('AO','氧化铝','元/吨','有色','电解铝核心原料，氧化铝新扩建项目是余热发电+废水零排放的大单来源'),
           ('SS','不锈钢','元/吨','有色','不锈钢利润=镍铁成本传导，钢厂技改/脱硝意愿先行指标'),
           ('LC','碳酸锂','元/吨','有色','锂价决定盐湖/锂云母项目景气度，直接影响储能配套投资意愿'),
           ('RB','螺纹钢','元/吨','黑色系','钢厂利润风向标：螺价走高 → 钢厂技改、环保与煤气发电投入意愿强'),
           ('HC','热轧卷板','元/吨','黑色系','制造业用钢景气度，板材厂资本开支与涂镀环保需求的先行指标'),
           ('I','铁矿石','元/吨','黑色系','钢厂成本大头，矿价坚挺说明钢厂生产积极，配套供电供汽需求稳定'),
           ('JM','焦煤','元/吨','黑色系','钢铁成本端+焦化配套：焦煤利润好 → 焦化废水/脱硫提标需求释放'),
           ('J','焦炭','元/吨','黑色系','焦化配套直接项：焦价=焦化利润，焦化废水/脱硫提标改造需求的先行指标'),
           ('FU','燃料油','元/吨','能源','海外自备电厂燃料参考（印尼线），燃油电厂燃料成本与替代方案比价'),
           ('SI','工业硅','元/吨','光伏','光伏组件上游原料，硅价 → 光伏项目投资意愿与 EPC 报价窗口'),
           ('PS','多晶硅','元/吨','光伏','光伏组件成本核心，直接影响我们光伏+储能 EPC 的投标报价空间'),
           ('AG','白银','元/吨','光伏','光伏银浆用量指标，银价高企侵蚀组件厂利润、影响光伏投资节奏')]
    UAS = ['Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
           'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0.0.0 Safari/537.36',
           'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:122.0) Gecko/20100101 Firefox/122.0']
    REFS = ['https://finance.sina.com.cn/futuremarket/', 'https://finance.sina.com.cn/futures/', 'https://finance.sina.com.cn/']
    def try_once():
        codes = ','.join('nf_' + c + '0' for c, *_ in cfg)
        req = urllib.request.Request('https://hq.sinajs.cn/list=' + codes, headers={
            'Referer': REFS[random.randrange(len(REFS))],
            'User-Agent': UAS[random.randrange(len(UAS))],
            'Accept': '*/*', 'Accept-Language': 'zh-CN,zh;q=0.9'})
        raw = urllib.request.urlopen(req, timeout=12).read().decode('gbk', 'ignore')
        rows = {}
        for line in raw.split(';'):
            m = re.search(r'hq_str_nf_(\w+)="([^"]*)"', line)
            if m and m.group(2):
                rows[m.group(1)] = m.group(2).split(',')
        out = []
        for code, name, unit, grp, hint in cfg:
            f = rows.get(code + '0')
            if not f or len(f) < 12: continue
            try:
                price = float(f[8]); prev = float(f[10])
                if price <= 0 or prev <= 0: continue
                out.append({'code': code, 'name': name, 'unit': unit, 'grp': grp,
                            'price': price, 'chg': round((price / prev - 1) * 100, 2),
                            'date': f[17][:10] if len(f) > 17 else '', 'hint': hint})
            except (ValueError, IndexError): continue
        return out
    for attempt in range(6):
        try:
            out = try_once()
            if out:
                _merge_spot(out)
                try: json.dump(out, open(METALS_CACHE, 'w', encoding='utf-8'), ensure_ascii=False)
                except Exception: pass
                return out
        except Exception as e:
            print('[WARN] 金属行情第 %d 次抓取失败: %r' % (attempt + 1, e))
        time.sleep(1.2 * (attempt + 1))
    if os.path.exists(METALS_CACHE):
        print('[WARN] 实时行情不可用，回退上次成功快照')
        return json.load(open(METALS_CACHE, encoding='utf-8'))
    print('[WARN] 金属行情为空，页面将不展示该模块')
    return []

def _merge_spot(items):
    """把硫磺/硫酸现货（生意社基准价，2026-11-18 用户拍板加）合并进行情列表。
    实时抓失败时回退 spot_cache.json；两者都没有就只显示期货品种。"""
    import spot_100ppi as _sp
    try:
        spot = _sp.fetch_spot(dry=False)
    except Exception as e:
        print('[WARN] 现货行情抓取失败: %r' % e)
        spot = None
    if not spot:
        spot = _sp.load_cached()
        if spot:
            print('[WARN] 现货实时抓取不可用，回退上次成功快照')
    items.extend(spot or [])

METALS = fetch_metals()

# ══════════════════════════════════════════════════════════════════════
# 关注门槛（2026-10-21 用户明确要求）
# 「这种几百万的项目放上去有什么用只会污染数据库」
# 投标是要花设计院人力的：一个 300 万的标，光投标成本就吃掉大半利润，
# 何况还有资质、业绩门槛。所以库里的项目分两类：
#   关注档  —— 金额 ≥ 3000 万  或  综合分为 A/B（能源主业中大型 / 有明确规模证据）
#   其余    —— 只做背景，不进主列表、不计入对手战绩、不计入客户金额
# ══════════════════════════════════════════════════════════════════════
# ══════════════════════════════════════════════════════════════════════
# 2026-10-21 用户第三次强调「几百万的没价值还会污染库」。
# 上一版留了个后门：A/B 级就算几百万也放进来（理由是「主业中大型」），
# 结果「能投的标」里混进 28 条 200 万-3000 万的：屋顶光伏 EPC、单一锅炉改造、
# 设计服务、EMC 合同能源管理…… 这些放主列表里，真正值得投的 3 亿储能站就被挤到第 2 页。
#
# 当时一刀切：招标类必须金额 ≥ 3000 万，A/B 级在「金额未知」时兜底。
#
# ⚠【2026-11-05 第三轮已被用户覆盖】「先按照金额呗，一个亿呗。无金额的就放到
#   那种不怎么关注的里面吧」→ 门槛改 1 亿、判定改纯金额（BR.focus_of），
#   **不再有 0.3~1 亿双命中、A/B 级兜底**。无金额 = w=0 留库，不是删。
#   下面这段保留作历史记录，别再照它改代码。
# ══════════════════════════════════════════════════════════════════════
WATCH_AMT = BR.AMT_FOCUS_MIN_YI   # 亿元。2026-11-05 第三轮用户：「一个亿呗」


def _seg_text(r):
    """判业务用的文本：标题 + 摘要 + 业主。标题权重最高，摘要补细节。"""
    return ' '.join(str(r.get(k) or '') for k in ('t', 'snip', 'buyer'))


def seg_of(r):
    """这条记录属于哪个业务层级"""
    return SM.classify(_seg_text(r))


def is_watch(r):
    """这条项目值不值得派人跟（= 页面「关注档」w 列）。

    2026-11-05 第三轮用户裁决简化为纯金额：「先按照金额呗，一个亿呗。
    无金额的就放到那种不怎么关注的里面吧」。
      金额 ≥1 亿        → w=1（重点关注）
      <1 亿 / 无金额    → w=0（不怎么关注，**留库，不删**）
    ⚠ 判据统一走 biz_rules.focus_of()（全链路唯一规则源），别在此另写阈值。
      旧的三段式（0.3~1 亿双命中 / A/B 级兜底）已废弃 —— 它把小额屋顶光伏、
      EMC 设计服务放进主列表，把真正的大项目挤到后面；用户这次明确先按金额。
    """
    return bool(BR.focus_of(r.get('amtY')))


# 立项/审批/重点项目名单：潜在机会，不是招标公告。
# 这类记录（浙江投资在线审批、江苏投资在线审批、各省重点项目清单）共 637 条，
# 用来看「哪些业主今年要动」很有用，但会挤占「能投的标」的位置，所以单独成区。
# 链接前缀压缩表：省市级站的 url 前缀高度重复，换成 #代码 存，
# 前端 href=U(u) 再拼回来。顺序敏感——长前缀必须排在短前缀前面，
# 否则 'http://jsggzy.jszwfw.gov.cn' 会先被 'http://' 之类的短前缀吃掉。
SITE_PREFIX = [
    ('http://jsggzy.jszwfw.gov.cn', 'js'),
    ('https://ggzy.zj.gov.cn', 'zj'),
    ('https://ggzy.hefei.gov.cn', 'hf'),
    ('https://ggzy.suzhou.gov.cn', 'sz'),
    ('https://ggzy.changzhou.gov.cn', 'cz'),
    ('https://www.shggzy.com', 'sh'),
    ('https://www.zbytb.com', 'zb'),
    ('https://www.gxxszb.com', 'gx'),
]

ST_LEAD = ('立项公示',)# 能投的标（有招标文件、有截止时间、能报名）
ST_TENDER = ('招标公告', '招标计划', '变更公告')
# 已结束（看结果、看对手）
ST_WIN = ('中标结果公示', '中标候选人公示')


def bucket(st):
    if st in ST_LEAD:
        return 'lead'
    if st in ST_WIN:
        return 'win'
    return 'tender'


# ── 中标单位取名白名单清洗（2026-10-24）────────────────────────────
# 对手榜 TOP1 常年挂着「合同价款」，19 次——那是从公告正文里正则抽出来的
# 非单位名。它占了「谁在拿单」第一名，营销经理会以为真有这么个单位。
# 判定很直接：单位名必定以法定后缀结尾（公司/集团/院/中心/股份/总厂等），
# 抽出来的东东没有后缀，也不含 ()（）里的角色注释，就当这条没抽到，留空。
_UNIT_SUFFIX = ('有限公司', '股份', '集团', '设计院', '研究院', '总院', '工程局',
                '总公司', '公司', '总厂', '分公司', '中心', '事务所', '联合体',
                '有限责任', '工程队', '研究院所', '大學', '大学')

# 明确不是单位名的脏值——这些词在公告里高频出现且容易被正则当成单位抓走
_BAD_UNIT = ('合同价款', '详见', '招标人', '采购人', '中标人', '第一中标', '中标价',
             '无 ', '暂定', '合计', '人民币', '万元', '亿元', '未知', '待定', '-', '/')


def _clean_unit(w):
    w = (w or '').strip()
    if not w:
        return ''
    # 长度异常：要么是脏词，要么是被截断的半个名
    if len(w) < 4 or len(w) > 60:
        return ''
    if any(b in w for b in _BAD_UNIT):
        return ''
    # 必须含法定单位后缀——「合同价款」「三通一平」这类自然落下来就是空
    if not any(u in w for u in _UNIT_SUFFIX):
        return ''
    return w


brief = []
_nDrop = [0]      # 被 judge 判纯噪声、连库都不进 的条数
# ── F30 过滤自检（2026-11-05 第 2 批）──────────────────────────────────
# 用户要「每次重跑输出：新增 N 条 → 命中哪条规则删了 M 条」，让过滤可见可验。
# 这里只做**计数与打印**，不改任何数据、不改 judge/semantic_drop 的判定结果。
# 唯一规则源仍是 biz_rules.py；此处不另写关键词、不另设阈值。
_dropJudge = [0]           # judge keep=False（纯噪声）
_dropSem = Counter()       # semantic_drop 命中，按规则码拆
_dropSemWhy = {}           # 每个规则码留一条示例原因
_keepGuard = Counter()     # 护栏 W/W2/W3/W4 保住、未删的条数
for r in D:
    # ── items 瘦身（2026-10-21 用户反馈「加载时间太长」）────────────────
    # items 原来 1.17MB，逐字段量过后发现三处纯浪费：
    #   url    220KB（18.8%）—— 省市级站的链接前半段完全一样，只存路径 + 一个域代码
    #   stages  19KB（ 1.6%）—— 前端根本没用到，纯占位
    #   hist   102KB（ 8.8%）—— 只有 438 条有，且只在卡片底部画「阶段链」，留 2 条够了
    # 省下来的空间让首屏渲染明显变快，信息一点没少。
    _u = r['url'] or ''
    for _pre, _code in SITE_PREFIX:
        if _u.startswith(_pre):
            _u = '#' + _code + _u[len(_pre):]
            break
    # 业务分层：sg=层级短码（省体积），sG=命中词，sR=层级序号，hm=是否主场
    # ── 业务规则判定（2026-10-23）───────────────────────────────
    # judge() 是采集/构建共用的唯一规则源：
    #   keep=False  → 纯噪声（无业务归属、无业主、无中标单位），连库都不进
    #   bucket      → 三档：lead（前端信号）/ tender / win
    #   investable  → 能不能进「找商机」严筛（iv=1）；同业/客户页签全留不受影响
    _j = BR.judge(r['t'], r.get('snip') or '', r.get('amtY'),
                  r.get('st') or '', r.get('buyer') or '', r.get('win') or '')
    if not _j['keep']:
        _nDrop[0] += 1
        _dropJudge[0] += 1
        continue
    # 2026-11-05：构建端接入入库前硬过滤（与采集端同一个 semantic_drop）。
    # 第二轮起 11 类词表 + N13 共 12 条全启用；第三轮补护栏 W4（组合标的）。
    _sd, _scode, _swhy = BR.semantic_drop(r['t'])
    if _sd:
        _nDrop[0] += 1
        _dropSem[_scode or '?'] += 1
        if (_scode or '?') not in _dropSemWhy:
            _dropSemWhy[_scode or '?'] = str(_swhy or '')[:60]
        continue
    if str(_scode or '').startswith('W'):
        _keepGuard[_scode] += 1
    _si = seg_of(r)
    b = {
        'id': r['id'], 't': r['t'], 'rg': r['rg'], 'city': r['city'], 'st': r['st'],
        'g': r['g'], 'sg': _si['seg'], 'sG': _si['kw'], 'sR': _si['rank'],
        'hm': 1 if SM.is_home(_si['seg']) else 0,
        # biz/sub 保留：前端 CSV、旧筛选还有零散引用，且和上游数据对得上时便于回溯
        'biz': r.get('biz') or '', 'sub': r.get('sub') or '',
        'buyer': r['buyer'], 'win': _clean_unit(r['win']),
        'amt': r['amtY'], 'amtTxt': r['amtTxt'][:40], 'd': r['d'], 'dl': r['dl'], 'p': r['p'],
        # amtK：金额口径。win=中标/成交/合同价，inv=项目总投资/投资估算。
        # 这两个数不能相加（能差 3~10 倍），前端分开显示、分开统计。
        'amtK': r.get('amtKind') or 'win',
        'url': _u, 'mode': r['mode'], 'snip': (r['snip'] or '')[:180],
        'sc': round(r['score']), 'nw': 1 if r.get('_new') else 0,
        'ind': infer_ind(r),
        'early': r.get('early') or '',
        'expect': r.get('expect') or '',
        'hist': [{'st': h['st'], 'd': h['d'], 'url': h['url']} for h in (r.get('hist') or [])][:2],
        # 分区 + 关注标记：前端据此分成「能投的标 / 已出的结果 / 立项线索」三栏，
        # 小项目收进「不关注」统计，不占主列表位置。
        'bk': _j['bucket'],
        'iv': 1 if _j['investable'] else 0,
        # dp=被严筛剔除的原因（只在 iv=0 时有值）。「全部」档里给人一个说法，
        # 不然用户看到「杭州地铁防滑垫」躺在库里会以为过滤没做。
        'dp': ('' if _j['investable'] else (_j['drop'] or '不符合找商机口径'))[:46],
        'w': 1 if is_watch(r) else 0,
        # linkbad=1 表示原文链接打不开（空壳站/登录墙），前端不给主按钮，改给搜索入口
        # 注意别用 dl：那个字段已经是「投标截止日」了
        'linkbad': 1 if (r.get('url') in LINKBAD) else 0,
        # 2026-11-18 §5.62：>2 年无推进的死线索标 stale=1，前端灰显置底。
        # 判定在 build_data 6.8（服务端口径红线），这里纯搬运。
        'stale': 1 if r.get('stale') else None,
    }
    # 附件清单 + 原始发布平台 + 信源分级
    _f = r.get('files') or []
    if _f:
        b['files'] = [{'n': x.get('n', ''), 'u': x.get('u', ''),
                       'ok': x.get('ok'), 'sz': x.get('sz')} for x in _f[:10]]
    _o = r.get('origin') or {}
    if _o.get('n') or _o.get('u'):
        b['org'] = {'n': _o.get('n', ''), 'u': _o.get('u', '')}
    if r.get('srcType') == 'reprint':
        b['rp'] = 1          # 转载站：链接不稳，前端提示
    if r.get('shell'):
        b['sh'] = 1          # 空壳页：原文抓不到，前端给搜索兜底
    brief.append(b)

# ---- 聚合：竞争对手（中标单位）----
def pure_pipe(r):
    t = r['t'] + ' ' + (r['snip'] or '')
    return bool(re.search(r'管网|管道|管廊|厂外管道|供热线路', t)) and not re.search(r'热电|发电|余热|锅炉|机组|电厂|储能|光伏|汽轮|煤气', t)

# 2026-10-21 改：战绩按「业务层级」统计，不再按老的 biz 五大类。
# 老口径下「废水处理」和「能源清洁高效利用」并列，结果对手榜 TOP12 里
# 一半是污水处理公司——这些人根本不是我们的对手，是同行的分公司业务对手。
win_rank = defaultdict(lambda: {'n': 0, 'amt': 0.0, 'seg': Counter(), 'rg': Counter(),
                                'items': [], 'home': 0, 'side': 0,
                                # name 存**首次见到的原写法**；键是规范化后的，
                                # 所以显示名要单独留一份，不能拿键当名字。
                                'name': ''})


def split_lead(w):
    """从「中标单位」字段里取出牵头单位。
    原始公告写法极其混乱，实测到的分隔符就有：、 , ， / ； ; + ＋ 以及「联合体：」
    例：
      「郑州康宁特环境工程科技有限公司+上海四方无锡锅炉工程有限公司联合体」
      「安徽省城建设计研究总院股份有限公司;中交上海航道局有限公司」
      「安徽君澜建工集团有限公司（联合体：安徽开源路桥第二工程有限责任公司」
    以前只切了 、 , ， / 四种，结果上面这些整串被当成一家公司，
    导致同一个对手在榜上分散成好几个名字、战绩算不准。

    ⚠⚠ 2026-10-22 修了一个**把公司名腰斩**的 bug：
       老代码把**所有**括号都换成 '|' 当分隔符：
           s = re.sub(r'[）)]', '|', s)
       于是「华光环保能源（西安）设计研究院有限公司」被切成
           ['华光环保能源', '西安', '设计研究院有限公司']
       取第一个 → 「华光环保能源」，后半截「（西安）设计研究院有限公司」直接没了。
       在页面上表现为集团汇总行里出现一个残缺的名字「华光环保能源（西安」，
       四库一平台也因此匹配不到（名字都不对，当然查不到）。
       正确做法：只有**「（联合体：…）」这类附注**才当分隔符，
       名称自带的括号（地区/专业/曾用名）必须原样保留。
    """
    s = (w or '').strip()
    s = re.sub(r'\s*联合体\s*$', '', s)
    # 全角/半角括号统一：同一家单位在公告里常一半写「（西安）」一半写「(西安)」，
    # 不统一就会被当成两家，战绩各算一半（实测华光环保能源就撞上了）。
    s = s.replace('（', '(').replace('）', ')')
    # 只把「(联合体: xxx」这种附注摊平，其余括号原地保留
    s = re.sub(r'\(\s*联合体\s*[:：]?\s*', '\x00|', s)
    if '\x00' in s:
        # 有联合体附注时，它的右括号才需要变成分隔符
        head, _, tail = s.partition('\x00')
        tail = re.sub(r'[）)]', '|', tail)
        s = head + '|' + tail.replace('\x00', '')
    parts = [p for p in re.split(r'[、,，/;；+＋|]', s) if p.strip()]
    # 2026-11-04：中标榜放开门槛后，一批**不是单位名**的脏值浮了出来
    # （之前被 is_watch 的 0.3 亿门槛挡着，现在 387 条全进来了）。
    # 实测最脏的几类：
    #   「合同价款」                       ← 表格列名被当成中标单位（19 次）
    #   「原则上为中标人。当排名第一…」     ← 公告正文句子（资格后审公告里常见）
    #   「详见评标报告」「若干」「/」「无」  ← 占位值
    # 这类值不在这里挡住，就会在榜单上排到前几名，看着非常荒唐。
    _NOT_UNIT = ('合同价款', '中标价', '中标金额', '投标报价', '详见', '原则上', '当排名',
                 '招标人', '采购人', '评标委员会', '若干', '无', '暂无', '/', '-', '—',
                 '元', '万元', '费率', '下浮', '优惠', '折扣',
                 # 公告正文里的法律条款片段（资格后审公告的通用条款，被切出来当过中标单位）
                 '因不可抗力', '不能履行合同', '放弃中标', '履约保证金', '被查实', '按照',
                 '可以按照', '招标文件', '投标文件', '评标报告', '中标候选人放弃')
    for p in parts:
        # 去掉「（第一中标候选人）」这类**尾部**注释；
        # 注意只剥位于末尾的括号，不要剥名称中间的（西安）（华东）这种
        p = re.sub(r'[（(](?:第[一二三]中标候选人|中标候选人|中标人|成交供应商|联合体|投标报价[^）)]*)[）)]\s*$', '', p)
        p = re.sub(r'^(第[一二三]中标候选人|中标人|成交供应商)\s*[:：]?\s*', '', p)
        p = p.strip()
        if len(p) < 4:
            continue
        if any(k == p or p.startswith(k) for k in _NOT_UNIT):
            continue
        # 单位名不该出现句号/分号/冒号；一旦出现说明抓到的是正文句子
        if re.search(r'[。；;：:]', p):
            continue
        # 单位名不该超过 40 字（最长的是「中国能源建设集团江苏省电力建设第三工程有限公司」24 字）
        if len(p) > 40:
            continue
        return p
    return ''


for r in D:
    w = (r['win'] or '').strip()
    if not w or len(w) < 4: continue
    if pure_pipe(r): continue        # 纯管网/管道施工不计入对手战绩
    # 2026-11-04 修：原来这里用 is_watch（跟单门槛 0.3 亿起）过滤，
    # 结果 394 条有中标单位的记录只剩 30 条进榜 —— 榜单只有 28 家，
    # 「中标情报」这个核心模块基本是空的。
    # 两个口径本来就不该共用：is_watch 回答「值不值得派人跟」（几百万的检修标当然不值），
    # 战绩榜回答「谁在拿标、拿了多少」（几百万的标恰恰能看出谁在渗透这个市场）。
    # 现在只排除明显不是工程标的两类：① 纯管网施工；② 金额有值但 < 100 万
    # （几十万的备件、耗材、印刷、物业服务，这类拿再多也说明不了竞争力）。
    # 金额未知的保留 —— 公告常不披露金额，一刀切会把大标也切掉。
    _amt = r.get('amt') or 0
    if _amt and _amt < 1e6:
        continue
    lead = split_lead(w)
    if len(lead) < 4: continue
    # 聚合键：全角括号统一成半角、去掉多余空格。
    # 同一家单位在公告里常一半写「（西安）」一半写「(西安)」，
    # 不归一会当成两家、战绩各算一半（实测华光环保能源就撞上了）。
    # 但**显示仍用原写法**——不能为了算账把人家名字改了。
    nkey = lead.replace('（', '(').replace('）', ')').replace(' ', '')
    _si2 = seg_of(r)
    v = win_rank[nkey]
    v['name'] = v.get('name') or lead
    v['n'] += 1
    if r['amt']: v['amt'] += r['amt']
    v['seg'][_si2['segname']] += 1
    v['rg'][r['rg']] += 1
    if SM.is_home(_si2['seg']): v['home'] += 1
    else: v['side'] += 1
    if len(v['items']) < 6:
        v['items'].append({'t': r['t'][:60], 'amt': r['amtY'], 'd': r['d'], 'rg': r['rg'], 'url': r['url']})

# 2026-11-04：放开门槛后 315 家里 260 多家只中过 1 次，榜单读起来全是陌生名字，
# 真正的对手反而被淹没。与「合作生态」那边同一套思路：
#   ≥2 次 或 单笔 ≥1 亿  → 进榜（有复购/大体量，说明是这行的常客）
#   其余 1 次的小单      → 不单独成行，但也不丢：并入下面的长尾统计，供「按规模筛」时看
MIN_TIMES, MIN_AMT = 2, 1.0

rivals = []
_long_tail = 0
for nkey, v in win_rank.items():
    name = v.get('name') or nkey
    if v['n'] < MIN_TIMES and v['amt'] / 1e8 < MIN_AMT:
        _long_tail += 1
        continue
    rivals.append({
        'name': name, 'kw': name[:6], 'n': v['n'], 'amt': round(v['amt'] / 1e8, 3),
        'main': v['seg'].most_common(1)[0][0] if v['seg'] else '',
        'segs': dict(v['seg']),
        # hm=主场(一级/二级)中标次数，sd=兼营(三级分公司业务)次数。
        # 前端靠这两个数把「真对手」和「污水口的人」分开排。
        'hm': v['home'], 'sd': v['side'],
        'rg': ','.join([k for k, _ in v['rg'].most_common(3)]),
        'items': v['items'],
    })

# ---- 集团归并：把同一集团内不同投标主体的战绩按集团口径聚合 ----
# 目的：华光环能这类「母体 + 设计院 + 子公司」分散投标的对手，按名称分行会让其
# 真实体量从榜单里隐身（单看母体仅 596 万，集团口径实为 6 亿+）。
_ALIAS_PATH = os.path.join(ROOT, 'raw', 'alias_groups.json')
GROUPS = []
if os.path.exists(_ALIAS_PATH):
    try:
        GROUPS = json.load(open(_ALIAS_PATH, encoding='utf-8')).get('groups', [])
    except Exception as e:
        print('[WARN] alias_groups.json 解析失败，跳过集团归并：%s' % e)


def match_group(name):
    for g in GROUPS:
        for kw in g.get('match', []):
            if kw in name:
                return g
    return None


grp_map = defaultdict(lambda: {'n': 0, 'amt': 0.0, 'biz': Counter(), 'rg': Counter(),
                               'subs': [], 'hm': 0, 'sd': 0, 'segs': Counter()})
ungrouped = []
for r in rivals:
    g = match_group(r['name'])
    if not g:
        r['group'] = ''
        r['subs'] = []
        ungrouped.append(r)
        continue
    r['group'] = g['name']
    r['subs'] = []
    if not g.get('merge', True):
        # 各局/各院独立投标，只打标签不合并
        ungrouped.append(r)
        continue
    v = grp_map[g['name']]
    v['n'] += r['n']
    v['amt'] += r['amt']
    v['biz'][r['main']] += r['n']
    # 集团口径也要累计主场/兼营次数，否则合并后的行会缺字段
    v['hm'] += r.get('hm', 0)
    v['sd'] += r.get('sd', 0)
    for _k, _c in (r.get('segs') or {}).items():
        v['segs'][_k] += _c
    for rg in r['rg'].split(','):
        if rg:
            v['rg'][rg] += 1
    v['subs'].append(r)

merged = []
for gname, v in grp_map.items():
    subs = sorted(v['subs'], key=lambda x: -x['amt'])
    if len(subs) < 2:
        # 只有一个主体命中，没必要聚合成「系」
        for s in subs:
            s['group'] = gname
            s['subs'] = []
            ungrouped.append(s)
        continue
    merged.append({
        'name': gname, 'kw': subs[0]['kw'], 'n': v['n'], 'amt': round(v['amt'], 3),
        'main': v['biz'].most_common(1)[0][0] if v['biz'] else '',
        'segs': dict(v['segs']), 'hm': v['hm'], 'sd': v['sd'],
        'rg': ','.join([k for k, _ in v['rg'].most_common(3)]),
        'items': [it for s in subs for it in s['items']][:6],
        'group': gname, 'subs': [{'name': s['name'], 'n': s['n'], 'amt': s['amt'],
                                 'rg': s['rg'], 'items': s['items']} for s in subs],
    })

rivals = merged + ungrouped
# 排序：主场中标次数优先。理由——一家只在污水口中标的公司，对我们没有任何威胁，
# 不该排在拿了 3 个煤气发电标的设计院前面。
rivals.sort(key=lambda x: (-x['hm'], -x['n'], -x['amt']))
print('[集团归并] 合并出 %d 个集团行（另有 %d 家打标签未合并）'
      % (len(merged), sum(1 for r in rivals if r.get('group') and not r.get('subs'))))

# ---- 聚合：业主 ----
# 业主榜只统计关注档项目：一个业主一年买 20 个几十万的零活，
# 不该把它顶到「战略客户」的位置上。
# 2026-10-21 用户口径：「业主我只有兴趣那些在（7个细分）招标较多的」
#          「有些业主画像都是看个名字差不多，可是他历史上都没有招过我们这些标的」
#
# 所以业主拆两块：
#   有效业主 (valid)  = 库内确实发过一级/二级业务的标 → 排前面，给完整档案卡
#   潜在业主 (latent) = 只在三级业务（污水/土壤）发过标，或者压根没发过
#                       → 二级位置简单展示，不放项目列表、不参与排序
# 判断依据用「主场标数 hm」，不用总条数。一个业主发了 20 个污水标，
# 对我们毫无意义，不能因此被当成大客户。
buyer_rank = defaultdict(lambda: {'n': 0, 'amt': 0.0, 'items': [], 'rg': '',
                                  'hm': 0, 'sd': 0, 'segs': Counter(),
                                  # 2026-10-22 新增：联系人 / 代理机构。
                                  # 前端 index.html 早就写好了展示代码（可点击拨号），
                                  # 但后端从来没产出过这两个字段 —— 那一块永远是空的。
                                  # 现在从公告详情里抽到的 contact/phone/agc 聚到这里。
                                  'contacts': [], 'agent': []})
_ckey = defaultdict(set)      # 去重：同一个业主，同一个人/电话只留一次
_akey = defaultdict(set)
for r in D:
    b = (r['buyer'] or '').strip()
    if not b or len(b) < 4: continue
    # 2026-11-04：与中标榜同一个口径问题。业主聚合原来也套 is_watch（0.3 亿起），
    # 于是「发过几个几百万标的中小业主」在业主库里完全不存在 —— 只有 67 家。
    # 业主库的用途是「谁在发包」，不是「哪个标值得跟」，门槛应该宽得多。
    # 这里只排除：① 金额有值但 < 100 万；② 纯管网施工（与中标榜口径一致）。
    # 「发过哪类业务」的主客判断仍由下面的 hm/sd 完成，不受影响。
    _bamt = r.get('amt') or 0
    if _bamt and _bamt < 1e6:
        continue
    if pure_pipe(r):
        continue
    _si3 = seg_of(r)
    _home3 = SM.is_home(_si3['seg'])
    v = buyer_rank[b]
    v['n'] += 1
    v['rg'] = r['rg']
    v['segs'][_si3['segname']] += 1
    if _home3: v['hm'] += 1
    else: v['sd'] += 1
    if r['amt']: v['amt'] += r['amt']
    # 联系人：只收真名的，同一个人只记一次，计数=它出现在几个公告里
    _cn = (r.get('contact') or '').strip()
    _ph = (r.get('phone') or '').strip()
    if _cn or _ph:
        _k = _cn + '|' + _ph
        if _k not in _ckey[b] and len(v['contacts']) < 8:
            _ckey[b].add(_k)
            v['contacts'].append({'name': _cn, 'phone': _ph, 'n': 1,
                                  't': r['t'][:40], 'url': r.get('url') or ''})
    # 代理机构：同一家代理多次出现就累加次数，多的排前面
    _ag = (r.get('agc') or '').strip()
    if _ag:
        for a in v['agent']:
            if a['name'] == _ag:
                a['n'] += 1
                if not a.get('phone') and _ph:
                    a['phone'] = _ph
                break
        else:
            if len(v['agent']) < 5:
                v['agent'].append({'name': _ag, 'phone': _ph, 'n': 1})
    # 潜在业主只需要 1 条样例说明「它发过什么」，不需要 6 条列表
    _cap = 6 if _home3 else 1
    if len(v['items']) < _cap:
        v['items'].append({'t': r['t'][:60], 'amt': r['amtY'], 'd': r['d'], 'st': r['st'],
                           'win': r['win'], 'url': r['url'], 'sg': _si3['segname']})

_all_buyers = [{'name': k, 'n': v['n'], 'amt': round(v['amt'] / 1e8, 3), 'rg': v['rg'],
                'hm': v['hm'], 'sd': v['sd'], 'segs': dict(v['segs']),
                'contacts': sorted(v['contacts'], key=lambda x: -x['n'])[:5],
                'agent': sorted(v['agent'], key=lambda x: -x['n'])[:3],
                'items': v['items']}
               for k, v in buyer_rank.items()]
# 有效业主：主场标数 ≥ VALID_OWNER_MIN_ITEMS
buyers = [x for x in _all_buyers if x['hm'] >= SB.VALID_OWNER_MIN_ITEMS]
buyers.sort(key=lambda x: (-x['hm'], -x['n'], -x['amt']))
latent = [x for x in _all_buyers if x['hm'] < SB.VALID_OWNER_MIN_ITEMS]
latent.sort(key=lambda x: (-x['n'], -x['amt']))
print('[业主拆分] 有效业主 %d 家（发过一级/二级业务的标）· 潜在业主 %d 家（只发过三级/未发过）'
      % (len(buyers), len(latent)))

# ---- 重点客户：拆「国内」与「海外」两块（2026-10-21 用户要求） ----
# 旧版只有海外中资出海，国内是用一份人工写的 44 家名单去撞库，撞中率极低（多数 0 条）。
# 现在国内改成【从业主库里自动筛】：凡是采购过我们能干的活（热电/供热/环保/新能源）
# 且项目数或金额够看的业主，就是值得维护的国内重点客户，按赛道分类。
ABMAP = {}
for c in AB.get('clients', []):
    key = c['name'].replace('（', '(').split('(')[0][:4]
    if key: ABMAP[key] = c

# ① 国内重点客户：从 buyers（业主聚合）反推
_D90 = (datetime.date.today() - datetime.timedelta(days=90)).isoformat()   # 近 90 天活跃度基线
CLIENT_MIN_N = 2          # 至少 2 个项目才进重点客户（1 条的多是偶发）
CLIENT_MIN_AMT = 0.5      # 或金额 ≥ 0.5 亿
domestic = []
for b in buyers:
    nm = b['name']
    if len(nm) < 4:
        continue
    subs = Counter()
    # 用业主名下记录反查赛道（buyers 里没带 biz，回 D 里找）
    rel = [r for r in D if r['buyer'] == nm]
    for r in rel:
        subs[r['biz']] += 1
    main_biz = subs.most_common(1)[0][0] if subs else ''
    n = b['n']
    # 2026-10-21 关键修正：分档必须看「主场标数 hm」，不能看总条数 n。
    # 一个业主发了 6 个农村污水标（三级分公司业务），按老规则会被判成 S 战略客户，
    # 但它从来没买过我们主场的活——这种业主对我们毫无意义。
    hm = b.get('hm') or 0
    amt = b.get('amt') or 0
    if hm < 1 and amt < CLIENT_MIN_AMT:
        continue
    # 分档：战略（主场≥2 或金额≥3亿）/ 重点（主场≥1 且金额≥1亿）/ 观察
    tier = 'S' if (hm >= 2 or amt >= 3) else ('A' if (hm >= 1 and amt >= 1) else 'B')
    # 赛道标签
    tags = [k for k, _ in subs.most_common(3)]
    # ── 业主画像（2026-10-21 补）：用户要的「业主画像 / 竞争对手画像」不是两张皮，
    #    核心就是回答三件事：这家业主爱买什么、给谁做、什么价位。
    #    ① buyN/buyAmt 采购频率与体量；② winList 主要供应商（谁在这家业主手里拿单最多）；
    #    ③ modeMix 承包模式偏好（EPC/F+EPC/EPC+O）；④ amtRange 单项目金额区间。
    win_cnt = Counter()
    mode_cnt = Counter()
    amts = []
    for r in rel:
        w = (r.get('win') or '').strip()
        if w and len(w) >= 3:
            win_cnt[w] += 1
        if r.get('mode'):
            mode_cnt[r['mode']] += 1
        # 注意：merged.json 里 amt 的单位是「元」，算区间要用 amtY（亿元），
        # 否则 3.2e9 这种原始值会直接显示成「3203779500.00 亿」。
        if r.get('amtY') and 0 < r['amtY'] < 100:
            amts.append(r['amtY'])
    win_top = [{'n': k, 'c': v} for k, v in win_cnt.most_common(4)]
    mode_top = [k for k, _ in mode_cnt.most_common(2)]
    rng = ''
    if amts:
        lo, hi = min(amts), max(amts)
        rng = ('%.2f–%.2f 亿' % (lo, hi)) if hi - lo > 0.01 else ('%.2f 亿' % lo)
    domestic.append({
        'name': nm, 'n': n, 'amt': round(amt, 3), 'rg': b.get('rg', ''),
        'latest': max([it['d'] for it in (b.get('items') or []) if it.get('d')], default=''),
        'main': main_biz, 'tags': tags, 'tier': tier,
        # hm=主场标数（一级/二级业务），sd=兼营标数（三级分公司业务）
        'hm': hm, 'sd': b.get('sd') or 0,
        'segs': b.get('segs') or {},
        'items': (b.get('items') or [])[:8],
        'wins': win_top, 'modes': mode_top, 'rng': rng,
        'recent': sum(1 for r in rel if (r.get('d') or '') >= _D90),
    })
# 排序必须按档位权重，不能按字符串——'S' > 'B' 但字典序里 'S' 排最后，
# 会导致 S 档全部被截断丢掉（曾踩过这个坑）
TIER_RANK = {'S': 0, 'A': 1, 'B': 2}
domestic.sort(key=lambda x: (TIER_RANK.get(x['tier'], 9), -x['amt'], -x['n']))
DOM_TOP = domestic[:120]      # 页面只展示前 120 家，避免过长
# ② 海外重点客户：人工维护的中资出海名单 + 关联本库记录
overseas = []
_seen_clear = set()
for c in CLIENTS:
    _ci = _CMAP.get(c) or {}
    kw = _ci.get('kw') or c
    kw = re.sub(r'(集团有限公司|股份有限公司|控股集团|集团|公司|股份|（[^）]*）|\([^)]*\)|（\d+）|\d{6})', '', kw)
    kw = kw.strip()
    if not kw or len(kw) < 2: kw = c[:4]
    hits = [r for r in D if kw and kw in (r['buyer'] + r['win'] + r['t'] + r['snip'])]
    hits.sort(key=lambda x: (x['amt'] or 0), reverse=True)
    grp = _ci.get('grp') or '其他制造'
    # 海外动态挂载：先精确按前 4 字找，再退一步做「包含匹配」。
    #   2026-10-22 加包含匹配的原因：新加的客户主体是外文名（DayOne / PT Equator Gate
    #   System Batam / BW Digital），前 4 字索引（ABMAP['DayO']）永远命中不了，
    #   结果这些客户卡上一条海外动态都不显示——数据明明入库了，卡上是空的。
    #   包含匹配会慢一点（70 家 × 26 个来源字符串），但这点开销可以忽略。
    ab = ABMAP.get(kw[:4]) or ABMAP.get(c[:4]) or {}
    if not ab:
        _nm = (c or '').replace('（', '(').split('(')[0]
        for _src in (AB.get('clients', []), AB2.get('clients', [])):
            for _cc in _src:
                _snm = (_cc.get('name') or '').replace('（', '(').split('(')[0]
                if _snm and _nm and (_snm in _nm or _nm in _snm):
                    ab = {'items': (ab.get('items') or []) + (_cc.get('items') or [])}
                    break
            if ab.get('items'):
                break
    for c2 in AB2.get('clients', []):
        k2 = c2.get('name', '').replace('（', '(').split('(')[0][:4]
        if (k2 and k2 == kw[:4]) or k2 == c[:4]:
            ab = {'items': (ab.get('items') or []) + (c2.get('items') or [])}
            break
    abitems = [x for x in (ab.get('items') or [])
               if x.get('title') and (x.get('url') or x.get('desc'))]
    # 2026-10-22：人工补录在 raw/oversea_extra.json 里的条目（比如巴淡岛这批），
    # 原来是「只进海外动态扁平列表、不进客户卡」——于是客户卡上看到的是
    # 「海外建厂 / 扩张动态 0 条」，得切到海外页才能看到，同一个事实两个地方不同步。
    # 现在按 name 把它挂回对应客户卡前面（人工整理的通常信息最全，排最前）。
    abitems = _EXTRABY.get(c, []) + abitems
    _seen_clear.add(kw[:4])
    overseas.append({
        'name': c, 'kw': kw, 'n': len(hits), 'grp': grp,
        # pri=1 江浙沪皖（第一优先）· pri=2 外地大厂（也接）
        'pri': _ci.get('pri') or 2,
        # why = 为什么这家会有海外能源需求（用户看这一句判断值不值得跟）
        'why': _ci.get('why') or '',
        # proj = 已知海外在建/规划基地
        'proj': _ci.get('proj') or '',
        'rg': _ci.get('rg') or '',
        'amt': round(sum(h['amt'] for h in hits if h['amt']) / 1e8, 3),
        'latest': max([h['d'] for h in hits if h['d']], default=''),
        'items': [{'t': h['t'][:60], 'amt': h['amtY'], 'd': h['d'], 'st': h['st'], 'win': h['win'], 'url': h['url']}
                  for h in hits[:8]],
        'abroad': [{'title': x['title'][:70], 'date': x.get('date') or '', 'tag': x.get('tag') or '',
                    # cut=我司切口。⚠ 必须在这里判、用**截断前**的 desc 判：
                    #   下面 desc 被截到 130 字，而很多条目的关键信息（"含装机 360 兆瓦
                    #   天然气发电站"）在 130 字之后。用截断后的文本判，
                    #   这些条目就会变成「看不出」——踩过这个坑，永钢那条就是。
                    'cut': x.get('cut') or OC.guess_cut(x['title'], x.get('desc') or ''),
                    # cutWhy：人工写的「这条线索具体能切什么活」，比 6 个粗标签精确，
                    # 前端优先显示它；没有就退回显示标签名。
                    # 空字符串统一转成 ''（JSON 里 null 会让前端 `o.cutWhy||''` 之外的分支报错）。
                    'cutWhy': x.get('cutWhy') or '',
                    'desc': (x.get('desc') or '')[:130], 'url': x.get('url') or ''}
                   for x in abitems[:6]],
    })
# 只在 AB / AB2 里出现、但不在人工名单里的海外客户，补进来（标 pri=3 表示「挖掘到的，未确认」）
# §5.118（2026-11-26 用户指出海螺两边对不上/重复）：这一支若与已有卡是**同一家企业**
# （名字互含，如「安徽海螺」vs「安徽海螺集团有限责任公司」），必须把 abroad 并进已有卡、
# 不能另开一张 pri=3 的影子卡 —— 否则海外动态被劈成两半，用户两边各看到一半还以为是重复。
for src in (AB.get('clients', []), AB2.get('clients', [])):
    for c in src:
        nm = c.get('name', '')
        k = nm.replace('（', '(').split('(')[0][:4]
        if not k or k in _seen_clear:
            continue
        # 同企业合并判定：与已有卡名互含（剥括号后一边包含另一边，短边 ≥3 字）
        _nm0 = nm.replace('（', '(').split('(')[0]
        _tgt = None
        for _ex in overseas:
            _en = _ex['name'].replace('（', '(').split('(')[0]
            _s, _l = (_nm0, _en) if len(_nm0) <= len(_en) else (_en, _nm0)
            if len(_s) >= 3 and _s in _l:
                _tgt = _ex
                break
        items = [x for x in (c.get('items') or []) if x.get('title')]
        _new_ab = [{'title': x['title'][:70], 'date': x.get('date') or '', 'tag': x.get('tag') or '',
                    'cut': x.get('cut') or OC.guess_cut(x['title'], x.get('desc') or ''),
                    'desc': (x.get('desc') or '')[:130], 'url': x.get('url') or ''} for x in items[:6]]
        if _tgt is not None:
            _have = {_a['title'][:14] for _a in _tgt.get('abroad', [])}
            for _a in _new_ab:
                if _a['title'][:14] not in _have:
                    _tgt.setdefault('abroad', []).append(_a)
                    _have.add(_a['title'][:14])
            _seen_clear.add(k)
            continue
        _seen_clear.add(k)
        grp = c.get('group') or '其他制造'
        overseas.append({
            'name': nm, 'kw': k, 'n': 0, 'grp': grp, 'pri': 3,
            'why': '新闻/公告中发现的出海动向，尚未确认是否属于我们业务范围',
            'proj': '', 'rg': '', 'amt': 0, 'latest': '',
            'items': [],
            # 2026-10-22：这一支也要算切口。原来漏了，导致「永钢中亚含装机 360 兆瓦
            # 天然气发电站」这种最该被看见的条目，标签是空的、排序掉到最后。
            'abroad': _new_ab,
        })
# 补 cutN：两支都追加完之后统一补，别写在中间分支里（写在中间时后面的条目补不到）。
for _c in overseas:
    for _a in _c.get('abroad', []):
        _a['cutN'] = OC.CUTS.get(_a.get('cut') or '', '')
# 排序：江浙沪皖优先（用户口径），再按行业，最后按库内命中数。
# 行业顺序按用户点名的重点：有色 → 水泥 → 数据中心 → 钢铁 → 化工 → 造纸 → 玻璃
# 2026-10-22：行业顺序统一成「业务优先级」，并由 oversea_clients.GROUPS 派生，
# 不再在这里硬编码第二份。原来的问题是：
#   ① 这里写死不认识「电力配套」，巴淡的 PLN/BP Batam 全部落到默认 9，排到最后；
#   ② 与 oversea_clients.py 的 GROUPS 顺序必须人工保持同步，迟早错位。
gorder = {g: i for i, (g, _d) in enumerate(OC.GROUPS)}
# 行业别名归一：历史数据里同时存在「有色 / 有色冶炼」「水泥建材 / 水泥」「化肥 / 化工化纤」。
# 不归一会导致同一个行业在筛选器里出现两次、各带一半数据（前端 abGrp() 里也有一份同样的映射）。
GALIAS = {'有色': '有色冶炼', '水泥建材': '水泥', '化肥': '化工化纤', '其他制造': '化工化纤'}
for _c in overseas:
    _c['grp'] = GALIAS.get(_c.get('grp') or '', _c.get('grp') or '其他制造')
overseas.sort(key=lambda x: (x['pri'], gorder.get(x['grp'], 9), -x['n'], -x['amt']))
clients = overseas   # 兼容旧代码引用

# ---- 平台：把库里实际出现的来源归并到清单平台，其余长尾按条数门槛收录 ----
plat_cnt = Counter(r['p'] for r in D if r['p'])
platforms = []
matched = set()
for p in IND.get('platforms', []):
    key = p['name'].split('（')[0].split('(')[0][:8]
    cnt = 0
    for name, c in plat_cnt.items():
        if key[:6] and (key[:6] in name or name[:6] in key):
            cnt += c
            matched.add(name)
    platforms.append({**p, 'cnt': cnt})
for name, cnt in plat_cnt.most_common():
    if name not in matched and cnt >= 3:
        platforms.append({'name': name, 'level': '行业/地方', 'url': '', 'cover': '', 'freq': '', 'cnt': cnt})
platforms.sort(key=lambda x: -x.get('cnt', 0))

# 海外信号汇总：全部客户动态平铺，按与我司业务关联度排序
REL_KW = ['发电','自备','电厂','电站','热','海水淡化','氧化铝','电解铝','镍','冶炼','园区','产业园','储能','余热','锅炉','蒸汽']
# ---- 微信线索（只进独立页签，绝不进商机库主表）----
_wx_path = os.path.join(ROOT, 'raw', 'wechat_leads.json')
wechat = {'updated': '', 'days': 0, 'items': []}
# 情报精选：竞对官网自动抓 + 微信深度稿，由 merge_digest.py 产出，这里只读不生成
digest = {'updated': '', 'n_src': 0, 'items': []}
_dg_path = os.path.join(ROOT, 'raw', 'digest.json')
if os.path.exists(_dg_path):
    try:
        digest = json.load(open(_dg_path, encoding='utf-8'))
        digest.setdefault('items', [])
        print('  情报精选 %d 条（官网 %d / 微信 %d）' % (
            len(digest['items']),
            sum(1 for x in digest['items'] if x.get('srcKind') == '官网'),
            sum(1 for x in digest['items'] if x.get('srcKind') == '微信')))
    except Exception as e:
        print('[WARN] digest.json 解析失败：%s' % e)
if os.path.exists(_wx_path):
    try:
        wechat = json.load(open(_wx_path, encoding='utf-8'))
        wechat.setdefault('items', [])
    except Exception as e:
        print('[WARN] wechat_leads.json 解析失败：%s' % e)
print('微信线索 %d 条（竞对 %d / 行业 %d）'
      % (len(wechat['items']),
         sum(1 for x in wechat['items'] if x.get('cat') == '竞对动态'),
         sum(1 for x in wechat['items'] if x.get('cat') == '行业动态')))

overseas = []
for cl in clients:
    for a in cl.get('abroad', []):
        txt = a['title'] + ' ' + (a.get('desc') or '')
        rel = sum(1 for k in REL_KW if k in txt)
        # 2026-10-22：透传客户卡阶段算好的 cut / cutN。
        #   ⚠ 这一行必须显式写出 cut 和 cutN，不能只写 **a 就算完——
        #   踩过：以为 **a 会带过来，结果 a 是客户卡 abroad 里的子对象，
        #   它的 cut 在上一段算好了，但 cutN 是在循环之后补的，
        #   两个循环顺序一乱，这里拿到的就是没有 cutN 的版本，
        #   统计时全部落到「看不出」（59 条），而客户卡上显示正常。
        #   所以宁可多写两个字段，把依赖关系写死在这里。
        overseas.append({'name': cl['name'], 'grp': cl['grp'], 'kw': cl['kw'], **a,
                         'cut': a.get('cut') or OC.guess_cut(a.get('title') or '', a.get('desc') or ''),
                         'cutN': a.get('cutN') or OC.CUTS.get(a.get('cut') or '', ''),
                         # cutWhy 也要显式写出。`**a` 里虽然有，但 a 是 abroad 的截断版，
                         # 走 _EXTRABY 补进来的条目 a 里没有 cutWhy，得回原始条目取。
                         'cutWhy': a.get('cutWhy') or _EXTRABY_WHY.get((a.get('title') or '')[:40], ''),
                         'rel': rel})
# ---- 三行业出海增量（数据中心/化肥/水泥，2026-10-19 上线）----
# 历史 bug（务必牢记）：这批增量最初只写进了 data.js，没落盘到 raw/ 持久源，
# 结果每次 update_weekly.py 全量重建就把它们冲掉（竞对 65→59、海外 76→71）。
# 现在统一从 raw/oversea_extra.json 读取并入，重建也不会丢。
try:
    _ex = json.load(open(os.path.join(RAW, 'oversea_extra.json'), encoding='utf-8'))
    _ex = _ex.get('items', _ex) if isinstance(_ex, dict) else _ex
    _seen = {(o.get('name'), (o.get('title') or o.get('t') or '')) for o in overseas}
    _n = 0
    for x in _ex:
        k = (x.get('name'), (x.get('title') or x.get('t') or ''))
        if k in _seen:
            continue
        txt = (x.get('title') or x.get('t') or '') + ' ' + (x.get('desc') or '')
        x = dict(x)
        x['rel'] = x.get('rel') or sum(1 for _k in REL_KW if _k in txt)
        # 2026-10-22：切口标签。人工写的 cut 优先，没有就按全文关键词兜底。
        x['cut'] = x.get('cut') or OC.guess_cut(x.get('title') or x.get('t') or '', x.get('desc') or '')
        x['cutN'] = OC.CUTS.get(x['cut'], '')
        overseas.append(x)
        _seen.add(k)
        _n += 1
    if _n:
        print('海外增量（三行业）并入 %d 条' % _n)
except Exception as e:
    print('[WARN] oversea_extra.json 未并入：%s' % e)

# ---- 微信深度稿里的海外项目 → 并入海外信号（2026-10-19，用户反馈）----
# 「情报精选」里的 S 级海外项目（如海螺印尼四类新能源）海外板块看不到——两个板块管道割裂。
# digest 本身已落盘 raw/digest.json，重建时可确定性派生，规则：
# 标题/摘要命中已知企业名才并入（挂到该企业、归入对应行业组），命中不了就不并（宁缺毋滥）。
FIRM_ALIAS = {'海螺': '安徽海螺集团有限责任公司', '华新': '华新水泥股份有限公司',
              '红狮': '红狮控股集团有限公司', '润泽': '润泽科技发展有限公司',
              '云天化': '云天化集团有限责任公司', '新洋丰': '新洋丰农业科技股份有限公司',
              '云图': '云图控股', '六国': '六国化工', '川金诺': '川金诺',
              '青山': '青山控股集团有限公司', '华友': '华友钴业股份有限公司',
              # 2026-11-30 §5.126：中伟在印尼的镍+铝布局是明显的用能客户，
              # 但别名表里没有它 → 出海速览里 S/A 档的中伟条目进不了线索档案。
              '中伟': '中伟新材料股份有限公司',
              '信发': '信发集团', '南山铝业': '山东南山铝业股份有限公司'}
# 按「项目标题」去重而不是按企业名——同一企业本来就应该有多条海外项目
_ovtitles = {(o.get('title') or o.get('t') or '')[:40] for o in overseas}
_n2 = 0
for _di in digest.get('items', []):
    if _di.get('tag') != '海外项目':
        continue
    _txt = (_di.get('t') or '') + (_di.get('sum') or '')
    _hit = next((v for k, v in FIRM_ALIAS.items() if k in _txt), None)
    if not _hit or (_di.get('t') or '')[:40] in _ovtitles:
        continue
    # 同一事件可能有两个来源（微信稿标题 + 手工整理的摘要措辞），标题不像但说的是一回事
    import difflib as _dl
    if any(o.get('name') == _hit and _dl.SequenceMatcher(
            None, (o.get('title') or ''), (_di.get('t') or '')).ratio() >= 0.5
           for o in overseas):
        continue
    _g2 = ('水泥' if any(z in _txt for z in ('海螺', '华新', '红狮'))
           else '数据中心' if '润泽' in _txt
           else '化工化纤' if any(z in _txt for z in ('云天化', '新洋丰', '云图', '六国', '川金诺'))
           else '有色冶炼' if ('华友' in _txt or '青山' in _txt) else '其他制造')
    # 2026-10-22：行业名统一。历史代码这里写的是「水泥建材 / 化肥 / 有色」，
    # 和 oversea_clients.py 的「水泥 / 化工化纤 / 有色冶炼」不是一套名字，
    # 结果同一个行业在筛选器里出现两次、各带一半数据。
    _c2 = OC.guess_cut(_di.get('t') or '', _di.get('sum') or '')
    overseas.append({'name': _hit, 'grp': _g2, 'kw': _hit,
                     'title': _di.get('t', ''), 'desc': _di.get('sum', ''),
                     'date': _di.get('d', ''), 'tag': '海外投资',
                     'cut': _c2, 'cutN': OC.CUTS.get(_c2, ''),
                     'url': _di.get('url', ''), 'rel': 6, 'src': _di.get('src', '')})
    _ovtitles.add((_di.get('t') or '')[:40])
    _n2 += 1
if _n2:
    print('微信深度稿海外项目并入 %d 条' % _n2)
# ── §5.82（2026-11-20 用户要求「做成每日采集的」）──────────────────
# 线索档案原本只吃每周一的 digest（微信稿），周中新签约（如海螺印尼四类新能源）
# 要等一周才进档案。出海速览 oversea_flash.json 每日更新，把其中 S/A 档且命中
# 已知业主别名的条目在这里并入线索档案（tag 按内容粗归），每日都有增量。
try:
    _ovf = json.load(open(os.path.join(ROOT, 'raw', 'oversea_flash.json'), encoding='utf-8'))
    _ovf_items = _ovf.get('items', []) if isinstance(_ovf, dict) else []
    _n3 = 0
    for _fi in _ovf_items:
        # 2026-11-30 §5.126：人工投喂（chan=manual，用户在对话里点名的线索）
        #   也并进线索档案。原来只放 S/A 两档，手工线索一律是 E 档 → 永远进不了视图。
        #   人工投喂本来就比自动档更可信，不该被档位挡在门外。
        if _fi.get('tier') not in ('S', 'A') and _fi.get('chan') != 'manual':
            continue
        _ft = _fi.get('t') or _fi.get('title') or ''
        _hit3 = next((v for k, v in FIRM_ALIAS.items() if k in _ft), None)
        if not _hit3 or _ft[:40] in _ovtitles:
            continue
        # 2026-11-30：「拟建 / 新建 / 拟在…建设」也是建厂线索，原来不在词表里，
        # 于是「中伟拟在印尼建 40 万吨电解铝」被归成「海外投资」而不是「海外建厂」。
        # 页面「项目线索」视图的内容标签依赖这个归类，归错就等于看不见。
        _tag3 = ('海外建厂' if any(k in _ft for k in ('建厂', '扩产', '投产', '落地',
                                                   '签约', '拟建', '新建', '建设', '开工',
                                                   '奠基', '拟在'))
                 else '海外投资')
        # 2026-11-30 §5.127：字段名写错了。raw/oversea_flash.json 用的是
        #   summary / date（全名），这里读的是 sum / d —— 于是并入线索档案的每一条
        #   desc、date 都是空字符串，卡片上时间是空的、摘要也是空的；grp 还硬写成 ''。
        #   中伟印尼 40 万吨电解铝上线后肉眼可见（date:"" desc:""），才发现这处一直错。
        #   兼容读法：全名优先，旧短名兜底（将来 raw 变格式也不至于又静默空掉）。
        _fsum = _fi.get('summary') or _fi.get('sum') or _fi.get('snip') or ''
        _fdate = _fi.get('date') or _fi.get('d') or ''
        _fgrp = _fi.get('leadIndustry') or _fi.get('grp') or ''
        overseas.append({'name': _hit3, 'title': _ft, 'desc': _fsum[:200],
                         'date': _fdate, 'tag': _tag3, 'grp': _fgrp,
                         'url': _fi.get('url', ''), 'rel': 6, 'src': _fi.get('src', '海外速览')})
        _ovtitles.add(_ft[:40])
        _n3 += 1
    if _n3:
        print('出海速览 S/A 并入线索档案 %d 条（每日增量）' % _n3)
except Exception as _e:
    print('[WARN] 速览并入线索跳过：', _e)

# ── §5.84（2026-11-20 用户裁决）：海外四视图行业过滤 ──
# 海外主线=有色/高用能制造（用热用电+海水淡化配套，看业主行业）。低用能行业
# （医药原料、纺织服装、食品、贸易等）即使「绿色建厂」也不是我们的单；除非正文
# 明确带能源切口词（自备电厂/余热/海水淡化/数据中心…）。
OV_DROP_IND = ('医药', '原料药', '制药', '药业', '纺织', '服装', '制衣', '食品',
               '饮料', '乳业', '家具', '玩具', '鞋', '化妆品', '日化', '包装印',
               '贸易公司', '房地产')
OV_ENERGY_CUT = ('自备电厂', '余热', '余气', '海水淡化', '动力岛', '电厂', '电站',
                 '供配电', '光伏', '垃圾焚烧', '热电', '变压器', '输变电',
                 '数据中心', '算力', '烧结', '冶炼', '电解铝', '熔盐')


def ov_industry_drop(txt):
    t = txt or ''
    if any(k in t for k in OV_ENERGY_CUT):
        return False
    return any(k in t for k in OV_DROP_IND)


# 2026-10-22 去重：同一条海外动态会从两个来源各进一次——
#   ① 客户卡（clients 里的 abroad）② raw/oversea_extra.json 手工补录，
#   两边 name 可能写成「海螺集团」和「安徽海螺集团有限责任公司」，标题一字不差。
#   之前只是按 (name, title) 判重，全称/简称不一致就漏了，页面上同一件事出现两次。
#   现在按「标题前 40 字」判重（标题是事实主体，company 名写法差异不影响）。
_ovseen = {}
_dedup = []
for _o in overseas:
    _k = (_o.get('title') or _o.get('t') or '')[:40]
    if not _k:
        _dedup.append(_o)
        continue
    if _k in _ovseen:
        # 已有：保留信息更全的那条（desc 长、有 cut、有 url 的优先）
        _old = _ovseen[_k]
        _score = lambda z: (len(z.get('desc') or '') > 0, bool(z.get('cut')), len(z.get('desc') or ''))
        if _score(_o) > _score(_old):
            _dedup[_dedup.index(_old)] = _o
            _ovseen[_k] = _o
        continue
    _ovseen[_k] = _o
    _dedup.append(_o)
if len(_dedup) != len(overseas):
    print('海外动态去重：%d → %d 条（同标题跨来源重复）' % (len(overseas), len(_dedup)))
overseas = _dedup

# §5.84：项目线索同样过行业过滤（低用能行业剔除，能源切口词放行）
_ov_before3 = len(overseas)
overseas = [o for o in overseas
            if not ov_industry_drop(' '.join([o.get('name') or '', o.get('title') or o.get('t') or '',
                                              o.get('desc') or '']))]
if len(overseas) != _ov_before3:
    print('项目线索行业过滤：%d → %d 条' % (_ov_before3, len(overseas)))

# 2026-10-22 补丁：去重之后补 cutWhy。
#   上面「三行业增量」那段只补了 cut / cutN，没补 cutWhy，导致前端标签退化成
#   6 个粗标签里的名字（「余热回收」），看不到人工写的那句「这条线索具体能切什么活」。
#   放在去重之后是因为要保证被保留下来的那条也带上（去重可能整条替换）。
for _o in overseas:
    if not _o.get('cutWhy'):
        _o['cutWhy'] = _EXTRABY_WHY.get((_o.get('title') or '')[:40], '')

# ── 2026-10-22 重写排序：从「报道条数」改成「业务价值」 ──
# 老规则 overseas.sort(key=rel) 的问题：rel 数的是「标题里命中几个业务关键词」，
# 于是「某公司签约某园区」这种泛泛标题得 3-4 分，而「巴淡强制新建数据中心自建
# 海水淡化厂」只有 1 个关键词（淡化）得 1 分、排到看不到的地方——
# **越是我们能直接接的活，排得越靠后**，这个排序其实是反的。
#
# 新规则三级排序：
#   ① 切口权重 cutW：海水淡化 / 自备电站 / 余热 这些「明确能接」的排前面，
#      机会池（opp）和看不出（空）排后面；
#   ② 合同额对数 amtLog：同一档里，金额大的先看（20 亿美元 > 1 亿美元，
#      但不会像线性排序那样让一个超大项目压掉全部小项目）；
#   ③ rel 和日期做兜底，保证同分时新的在前。
# 切口权重。这几个数字是「业务判断」，不是技术参数，改之前先想清楚：
#   water=0  放第一位。理由：巴淡岛把 SWRO 写成了核准前置条件，水是「不建就批不了」
#            的刚需，而且我司海外定位里海水淡化是差异化那一块，不是配角。
#             踩过：一开始 water 和 power 都设 0，于是同分之下按金额排，
#            DayOne 那条「监管强制新建数据中心自建 SWRO」只值 1100 万美元，
#            被 126 亿美元的电站项目压到十几名开外——**最该看见的那条看不见**。
#   power=1  自备电站是我司最核心的活，量也最大。
#   waste=1  余热回收是标准产品，同权重。
#   cogen/grid 依次靠后；opp=机会池；'' = 看不出，一律沉底。
CUT_W = {'water': 0, 'power': 1, 'waste': 1, 'cogen': 2, 'grid': 3, 'opp': 4, '': 5}
_MONEY_RE = re.compile(r'(\d+(?:\.\d+)?)\s*(亿|千万|万)\s*(美元|印尼盾|新元|元|人民币|卢比)?')


def _amt_log(txt):
    """从文本里粗取金额量级，返回 log10(美元) 供排序。取不到返回 0。

    只用于**排序**，不进展示。所以允许粗：宁可把「30 公顷」误当金额，
    也不为了精确去写一个复杂的 NLP——排序错一位没人看得出来，
    展示错一个数字就是事故。
    """
    best = 0.0
    for m in _MONEY_RE.finditer(txt or ''):
        try:
            v = float(m.group(1))
        except ValueError:
            continue
        unit, cur = m.group(2), (m.group(3) or '')
        v *= {'亿': 1e8, '千万': 1e7, '万': 1e4}.get(unit, 1)
        if '印尼盾' in cur or '卢比' in cur:
            v /= 15000.0          # 约 1 美元 ≈ 15000 印尼盾
        elif '新元' in cur:
            v /= 1.35
        elif '元' in cur or '人民币' in cur:
            v /= 7.2
        if v > best:
            best = v
    return math.log10(best) if best > 1 else 0.0


def _amt_key(x):
    """金额优先、其次关联度。写成元组是为了让上面第二次 sort 一句话说清排序依据。"""
    return (x.get('amtLog') or 0, x.get('rel') or 0)


for _o in overseas:
    _o['cutW'] = CUT_W.get(_o.get('cut') or '', 4)
    _o['amtLog'] = round(_amt_log((_o.get('title') or '') + ' ' + (_o.get('desc') or '')), 2)
# 三级排序，写法要绕一下：
#   Python 的 sort 是稳定的，所以从「最不重要的键」开始连续排三次，
#   最终结果就是按「最重要 → 最次要」的优先级排好。
#   日期是字符串没法取负，正好用稳定的多次排序解决，不用写奇怪的 key。
overseas.sort(key=lambda x: x.get('date') or '', reverse=True)   # ③ 新的在前
overseas.sort(key=lambda x: _amt_key(x), reverse=True)           # ② 金额大的在前
overseas.sort(key=lambda x: x['cutW'])                           # ① 切口优先级（升序，0 最优先）
_cutc = Counter(o.get('cutN') or '（看不出）' for o in overseas)
print('海外动态 %d 条，切口分布：%s' % (len(overseas), ' · '.join('%s %d' % (k, v) for k, v in _cutc.most_common())))

# 页面顶部“数据更新”日期
# ------------------------------------------------------------------
# 历史 bug（务必牢记）：早期版本把「文件名里的日期」直接当作页面更新日期。
# 后果有两个：
#   ① 正则只认 2026-10-07.json 这类裸文件名，而 raw/early/ 下都是
#      early-2026-10-12.json、jigai-js-2026-10-10.json 这种带前缀的，全部落空；
#   ② 即便匹配上了，只要本周没产出命名规范的增量文件，页面日期就永远停在旧值，
#      数据其实已经更新了却显示没更新 —— 用户多次反馈“怎么还是 X 号的数据”根因在此。
# 现在改为：updated = 真实构建时刻（用户关心的是“今天有没有跑”），
#          dataAsOf = 源文件里的最新日期（溯源用，不影响展示）。
# ⚠ 2026-12-07 修：原来直接用 time.strftime，而 GitHub runner 是 UTC，
#   于是页面上「更新于 2026-12-06 16:59」实际是北京 12-07 00:59 ——
#   用户看到的是「昨天的」，每天差 8 小时，跨零点就成了「没更新」。
#   现在一律按北京时间（UTC+8）取，页面显示的钟点 = 用户看表看到的钟点。
_CN_TZ = dt.timezone(dt.timedelta(hours=8))


def _cn_now():
    return dt.datetime.now(_CN_TZ)


_build_day = _cn_now().strftime('%Y-%m-%d')

# ── dataAsOf 的取值来源（2026-11-04 再修一次）────────────────────────────
# 上一版只看 raw/weekly、raw/early 两个目录的文件名日期。问题出在 metals/digest
# 这条链路：它只把 merged.snapshot.json 拷过来重建页面，根本不刷这两个目录，
# 于是线上 dataAsOf 从 11-03 退回 10-27，页面直接亮「⚠ 4 天没有新公告」的假红灯。
# 现在按「谁更可信」分三级取，取到即止：
#   ① merged.json / D（真正进了库的公告）里 max(d) —— 最可信，直接反映"最后一条公告是哪天"
#   ② raw/weekly、raw/early 文件名里的日期 —— merged 为空时的兜底
#   ③ 构建日 —— 都没有的情况下别显示 1970
_latest_weekly = ''
_asof_from = 'none'


def _max_day(rows):
    ds = [(r.get('d') or r.get('date') or '')[:10] for r in (rows or [])]
    ds = [d for d in ds if re.match(r'^\d{4}-\d{2}-\d{2}$', d or '')]
    return max(ds) if ds else ''


_d0 = _max_day(D)
if _d0:
    _latest_weekly, _asof_from = _d0, 'merged(公告日期)'
else:
    _dates = []
    for _sub in ('weekly', 'early'):
        _dd = os.path.join(ROOT, 'raw', _sub)
        if not os.path.isdir(_dd):
            continue
        for f in os.listdir(_dd):
            # 从任意文件名（含前缀、含渠道名）中提取日期，不再要求裸文件名
            _dates.extend(re.findall(r'\d{4}-\d{2}-\d{2}', f))
    if _dates:
        _latest_weekly, _asof_from = max(_dates), 'raw/weekly|early(文件名)'
    else:
        _latest_weekly, _asof_from = _build_day, '构建日(兜底)'
print('dataAsOf(D口径，仅供参考)=%s  来源=%s；最终写入以 brief（入库）口径为准' % (_latest_weekly, _asof_from))

# 行业动态先算出来，供「重点客户打通」复用（2026-10-20）
# §5.73（2026-11-20）：兜底解码 HTML 实体——实测「中国中铁&amp;中国大唐」带 &amp; 上页面。
# 采集端（mine_bjx.extract）已修，这里再兜一道，任何源漏网都到不了前端。
import html as _html_unesc
def _u(s):
    return _html_unesc.unescape(s) if s and ('&' in s) else (s or '')
TRENDS = ([{**t, 'title': _u(t.get('title')), 'desc': _u(t.get('desc'))}
           for t in IND.get('trends', [])
           if '微信' not in (t.get('source') or '')
           and (t.get('tag') or '') != '微信快讯']
          + [{'title': d.get('t', ''), 'desc': d.get('sum', ''),
              'date': d.get('d', ''), 'source': d.get('src', ''),
              'tag': '行业动向' if d.get('tag') in ('行业动向', '政策资质') else d.get('tag', ''),
              'url': d.get('url', '')}
             for d in digest.get('items', [])
             if d.get('tag') in ('行业动向', '政策资质')])

# 省市发改委「项目/能源公示」（2026-10-27 补源方案 A 新建 crawl_fgw.py）：
# 政府侧一手信号 —— 省发改委「哪台机组纳入规划/优选排序/中选主体」这类名单，
# 行业媒体不会报。存量会累积（去重按标题前 34 字），一天几十条。
try:
    _fgw = json.load(open(os.path.join(RAW, 'fgw_news.json'), encoding='utf-8'))
    _have3 = {t['title'][:34] for t in TRENDS}
    _add3 = [{'title': x['t'], 'desc': '', 'date': x.get('d', ''),
              'source': x.get('src', ''), 'tag': x.get('cat', '项目与能源公示'),
              'url': x.get('url', '')}
             for x in _fgw if x.get('t') and x['t'][:34] not in _have3]
    TRENDS += _add3
    print('省市发改委公示并入行业动态 %d 条' % len(_add3))
except Exception as e:
    print('[WARN] fgw_news.json 未并入：%s' % e)

# ── 立项 / 核准公示 → 业务信号（2026-10-27 补源方案 A）────────────────────────
# 用户问「业务信息监测为什么只有 3 条」，根因是 trends 池只吃行业媒体（北极星 + 微信），
# 而电力垂直媒体根本不报「马钢要建 145MW 煤气发电」这种事——
# 这类「有厂要建」的一手信号其实一直躺在 merged.json 里（642 条立项公示，422 条命中赛道），
# 只是从没喂给信号判定。这里把它们转成 trends 条目，sigJudge 会自动打标。
#   · 只收近 24 个月（太旧的立项早变招标/中标，不该再当"信号"）
#   · 必须命中赛道词（热电/余热/煤气/自备电/冶炼…），光伏风电单独限流避免刷屏
#   · desc 里拼上 地点·规模·业主·来源，卡片上一眼能看出是不是目标项目
try:
    _mg = json.load(open(os.path.join(ROOT, 'merged.json'), encoding='utf-8'))
    _cut2 = (datetime.date.today() - datetime.timedelta(days=730)).isoformat()
    _SIG_KW = re.compile(
        r'热电|供热|余热|发电|锅炉|燃气轮机|蒸汽|煤气|高炉|转炉|烧结|焦化|焦炉|'
        r'焚烧|生物质|钢铁|冶炼|电解铝|有色|自备电|能源站|数据中心|储能|垃圾|污泥|'
        r'超超临界|亚临界|背压|热电联产|CCPP|余压|余气')
    _PV_KW = re.compile(r'光伏|风电|太阳能')
    _have2 = {t['title'][:34] for t in TRENDS}
    _add2, _pv_n = [], 0
    for _r in (_mg or []):
        if _r.get('st') not in ('立项公示', '招标计划'):
            continue
        _t = (_r.get('t') or '').strip()
        if not _t or _t[:34] in _have2:
            continue
        _d = _r.get('d') or ''
        if not _d or _d < _cut2:
            continue
        if not _SIG_KW.search(_t):
            continue
        if _PV_KW.search(_t):
            _pv_n += 1
            if _pv_n > 25:          # 光伏风电项目量大，限流，别把真信号冲掉
                continue
        _bits = []
        if _r.get('city'):
            _bits.append(_r['city'])
        if _r.get('rg'):
            _bits.append(_r['rg'])
        if _r.get('mw'):
            _bits.append('%sMW' % int(_r['mw']))
        if _r.get('amt'):
            _bits.append('%.2f 亿' % (float(_r['amt']) / 1e8))
        if _r.get('buyer'):
            _bits.append('业主 ' + str(_r['buyer'])[:20])
        _desc = (_r.get('snip') or '').strip()[:150]
        if _bits:
            _desc = (' · '.join(_bits)) + ('　' + _desc if _desc else '')
        _add2.append({'title': _t, 'desc': _desc, 'date': _d,
                      'source': (_r.get('p') or '')[:30] or '项目立项公示',
                      'tag': '项目立项',
                      'url': _r.get('url') or ''})
        if len(_add2) >= 320:
            break
    TRENDS += _add2
    print('立项/核准公示并入行业动态 %d 条（近 24 个月·赛道命中）' % len(_add2))
except Exception as e:
    print('[WARN] merged.json 立项公示未并入：%s' % e)

# 北极星电力网（2026-10-20 新增渠道）：行业动态原来只靠微信快讯，微信渠道堵死后断粮，
# 北极星是电力/环保垂直媒体且静态可直抓，实测每轮 190+ 条。只收 30 天内、带日期的。
try:
    _bjx = json.load(open(os.path.join(RAW, 'bjx_news.json'), encoding='utf-8'))
    _bjx = _bjx.get('items', _bjx) if isinstance(_bjx, dict) else _bjx
    _cut = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    _add = [{'title': x['t'], 'desc': '', 'date': x.get('d', ''),
             'source': x.get('src', ''), 'tag': x.get('cat', '电力'),
             'url': x.get('url', '')}
            for x in _bjx if x.get('d') and x['d'] >= _cut]
    _have = {t['title'][:34] for t in TRENDS}
    _add = [x for x in _add if x['title'][:34] not in _have]
    TRENDS += _add
    print('北极星电力网并入行业动态 %d 条（近 30 天）' % len(_add))
except Exception as e:
    print('[WARN] bjx_news.json 未并入：%s' % e)

# ---- 打通：重点客户 ← 情报精选 + 行业动态（2026-10-20，用户反馈）----
# 原本四个板块各自孤立：客户卡片只有招标项目，看不到该客户的新闻和行业动向。
# 现在按客户名关键词把「情报精选」和「行业动态」里提到该客户的内容聚合到客户卡片上。
_cli_hit = 0
for _c in clients:
    _kw = (_c.get('kw') or '').strip()
    # 太短的词（如「沙钢」2 字）容易满屏误匹配，至少要 3 个字才做聚合
    _core = _kw if 3 <= len(_kw) <= 6 else _kw[:4]
    _c['news'] = []
    _c['newsN'] = 0
    if len(_core) < 3:
        continue
    _pool = []
    for _x in digest.get('items', []):
        if _core in ((_x.get('t') or '') + (_x.get('sum') or '')):
            _pool.append({'t': _x.get('t', ''), 'd': _x.get('d', ''),
                          'src': _x.get('src', ''), 'tag': _x.get('tag', ''),
                          'lvl': _x.get('level', ''), 'url': _x.get('url', '')})
    for _x in TRENDS:
        if _core in ((_x.get('title') or '') + (_x.get('desc') or '')):
            _pool.append({'t': _x.get('title', ''), 'd': _x.get('date', ''),
                          'src': _x.get('source', ''), 'tag': _x.get('tag', ''),
                          'lvl': '', 'url': _x.get('url', '')})
    _seenk = set()
    _out = []
    for _n in sorted(_pool, key=lambda z: (z.get('d') or ''), reverse=True):
        _k = _n['t'][:30]
        if _k in _seenk:
            continue
        _seenk.add(_k)
        _out.append(_n)
    _c['news'] = _out[:6]
    _c['newsN'] = len(_out)
    if _out:
        _cli_hit += 1
print('重点客户打通：%d 家命中精选/行业动态' % _cli_hit)

# 业主 / 供应商关系图谱（由 build_owner_graph.py 预计算）
_GRAPH = {'owners': [], 'suppliers': [], 'nOwner': 0, 'nSupplier': 0, 'nRel': 0}
_gp = os.path.join(RAW, 'owner_graph.json')
if os.path.exists(_gp):
    try:
        _GRAPH = json.load(open(_gp, encoding='utf-8'))
        print('关系图谱：业主 %d 家 / 供应商 %d 家'
              % (_GRAPH.get('nOwner', 0), _GRAPH.get('nSupplier', 0)))
    except Exception as e:
        print('[WARN] owner_graph.json 解析失败：%s' % e)
else:
    print('[WARN] 缺 owner_graph.json，业主画像板块将为空（先跑 build_owner_graph.py）')

# ── 竞企/伙伴档案挂「库内战绩」（2026-10-21）──────────────────────────
# 用户原话：「画像还是同业与伙伴这块是重点画像」。现有 65 家竞企 + 52 家伙伴，
# strength 描述都很厚（平均 183 字），但完全是「百度百科式的静态介绍」，
# 跟本库 1954 条真实中标数据一点没打通——看的人不知道它到底在江浙沪皖拿过什么。
# 这里按「名称/简称/别名」三重匹配把中标记录反向挂到档案上：
#   hits  该单位在本库的中标记录（只留关注档：≥3000 万或 A/B 级）
#   wStat {n 次数, amt 累计金额, rg 区域分布, first/last 时间, top 最大单}
# 匹配不到的空档案也会标 hit=0，前端好区分「没证据」和「真没有」。
def _aliases(o):
    """从档案名里拆出所有可用于匹配的写法。"""
    nm = o.get('name') or ''
    out = []
    cands = [nm]
    for m in re.finditer(r'[（(]([^）)]+)[）)]', nm):
        cands.append(m.group(1))
    for seg in re.split(r'[/、]', nm):
        cands.append(seg)
    for seg in re.split(r'[（(/、]', nm):
        cands.append(seg)
    for c in cands:
        c = re.sub(r'\s+', '', c or '')
        # 太短的名字（"上海"、"设计院"）会误伤，统一要求 ≥4 字
        if len(c) >= 4 and c not in out:
            out.append(c)
    return out


def attach_track(orgs):
    """把本库中标记录挂到竞企/伙伴档案上，原地修改并返回。"""
    if not orgs:
        return orgs
    # all_wins 是全口径（含几百万的小项目），wins 是关注档。
    # 档案卡上「N 次中标」按全口径数，金额按关注档算——次数骗不了人，
    # 但把 200 万的服务采购也算进去会让人以为它拿了 200 个大标。
    all_wins = [b for b in brief if b['win']]
    wins = [b for b in all_wins if is_watch(b)]
    # 同一家单位在 industry.json 里可能存在两条档案（一条全称、一条简称），
    # 别名一交叉就互相抢命中，页面上会出现两个都写「命中 2 次」的重复卡。
    # 先按别名集合做一次去重：候选别名被另一条档案的「全称」完全包含时，
    # 说明是同一个主体，直接跳过（保留名字更长的那个）。
    for _o in orgs:
        _o['_aliases'] = _aliases(_o)
    _owner = {}
    for _o in orgs:
        for _a in _o['_aliases']:
            _owner.setdefault(_a, []).append(_o)
    for o in orgs:
        # 只留「本档案自己的全称 + 自己独有的别名」：
        # 若某个别名同时也是一份更长名字档案的全称，说明它属于那家，让出去。
        _full = (o.get('name') or '')
        aliases = []
        for a in o['_aliases']:
            rivals = _owner.get(a, [])
            longer = [z for z in rivals if z is not o and len(z.get('name') or '') > len(_full)]
            if longer and a != _full:
                continue
            aliases.append(a)
        hits, seen = [], set()
        for b in wins:
            if b['id'] in seen:
                continue
            for a in aliases:
                if a in b['win']:
                    hits.append(b)
                    seen.add(b['id'])
                    break
        # 口径：只数关注档（≥3000 万 或 综合分 A/B）。
        # 2026-10-21 用户原话「几百万的项目放上去只会污染数据库」——
        # 之前这里用了全口径，结果「中国联合工程」显示命中 3 次、金额 0 亿，
        # 看着像拿了三个大标却一分钱没花。现在次数和金额同一口径，不再自相矛盾。
        n_all = len(hits)
        hits.sort(key=lambda x: (x.get('amt') or 0), reverse=True)
        o['hits'] = [{k: h.get(k) for k in ('id', 't', 'buyer', 'win', 'amt', 'd', 'rg', 'st', 'url')}
                     for h in hits[:8]]
        o['wStat'] = {
            'n': len(hits),
            'nAll': n_all,
            'amt': round(sum(h.get('amt') or 0 for h in hits), 3),
            'rg': dict(Counter(h['rg'] for h in hits if h.get('rg')).most_common()),
            'last': max((h.get('d') or '' for h in hits), default=''),
            'top': (max(hits, key=lambda h: h.get('amt') or 0)['amt'] if hits else 0),
            'topT': (max(hits, key=lambda h: h.get('amt') or 0)['t'][:60] if hits else ''),
        }
        o.pop('_aliases', None)
    return orgs


# 竞企和伙伴放在一起认领：一条中标记录只能归一家，否则同一笔 4.475 亿的
# 联合体标会被「阜阳城投建设」和「阜阳生态环境科技」各算一遍，排行榜直接失真。
IND['competitors'] = attach_track(IND.get('competitors', []))
IND['partners'] = attach_track(PARTNERS if 'PARTNERS' in globals() else IND.get('partners', []))
_all_orgs = (IND.get('competitors') or []) + (IND.get('partners') or [])
if _all_orgs:
    # 重建一份「行内多个主体」的映射：同一条记录被几家认领，就按几家均分金额
    _claim = {}
    for _o in _all_orgs:
        for _h in (_o.get('hits') or []):
            _claim.setdefault(_h['id'], []).append(_o)
    _multi = sum(1 for v in _claim.values() if len(v) > 1)
    if _multi:
        print('[联合体分摊] %d 条中标记录被多家同时认领，按家数均分金额' % _multi)
    for _hid, _owners in _claim.items():
        if len(_owners) < 2:
            continue
        _k = len(_owners)
        for _o in _owners:
            _ws = _o.get('wStat') or {}
            _ws['n'] = max(1, int(round((_ws.get('n') or 0) / _k)))
            # 金额：从原值里扣掉重复部分（原值把同一笔算了 _k 次）
            _ws['amt'] = round((_ws.get('amt') or 0) * (1 - (_k - 1) / _k), 3)
            _ws['joint'] = 1
            _o['wStat'] = _ws

# ── 海外：速览 + 备案（2026-11-04 新增，海外页签改成四视图）───────────────
# 为什么分成两坨而不是塞进 overseas：
#   用户原话「备案 23 条要不要跟新闻 80 条混在一起？那肯定不是啊，那都不是一个东西」。
#   overseas（新闻）是「听说谁要去哪建厂」，可能黄；
#   odi（备案）是「发改委已经登记了」，确定但晚一点。两者的可信度和用途不一样，
#   混在一个数组里就再也分不开了。所以这里保持物理分开，前端用视图分开呈现。
def _load_oversea_extra():
    import html as _html
    flash, odi = [], []
    _ov_indrop = [0]
    p1 = os.path.join(ROOT, 'raw', 'oversea_flash.json')
    if os.path.exists(p1):
        try:
            d = json.load(open(p1, encoding='utf-8'))
            for x in (d.get('items') or []):
                # 搜狗跳转链接里的 &amp; 是采集时原样带出来的，浏览器不会二次解码，
                # 直接拼进 href 会点开 404。这里统一反转义一遍。
                u = _html.unescape(x.get('url') or '')
                _it = {'t': x.get('title') or '', 'u': u,
                       's': x.get('src') or '', 'd': x.get('date') or '',
                       'm': (x.get('summary') or '')[:120],
                       'sc': x.get('sc') or 0}
                # 2026-11-08 §5.52：sogou 跳转链对机房 IP 一律 302 antispider，
                # 老 11 条点开全是验证码。标记出来让前端降级成「用标题搜」，
                # 不能让人点进白屏 —— 前端判据 x.ld === 1。
                if x.get('linkdead'):
                    _it['ld'] = 1
                if x.get('tier'):
                    _it['tier'] = x.get('tier')
                if x.get('chan'):
                    _it['chan'] = x.get('chan')
                # 产业投资线索字段随每日重建保留，邮件和后续项目状态跟踪不依赖临时计算。
                for _lead_field in ('leadKey', 'leadActor', 'leadIndustry', 'leadStage',
                                    'leadGeo', 'energyOpportunity', 'sourceStatus'):
                    if x.get(_lead_field):
                        _it[_lead_field] = x.get(_lead_field)
                if ov_industry_drop(_it['t'] + ' ' + _it['m']):
                    _ov_indrop[0] += 1
                    continue
                flash.append(_it)
            flash.sort(key=lambda y: (y['d'], y['sc']), reverse=True)
        except Exception as e:
            print('  ⚠ 速览读取失败：%s' % e)
    p2 = os.path.join(ROOT, 'raw', 'invest_odi_pick.json')
    if os.path.exists(p2):
        try:
            d = json.load(open(p2, encoding='utf-8'))
            for x in (d.get('items') or []):
                # §5.84：低用能行业（医药/纺织/食品/贸易…）备案剔除，速特药业类不再混入
                if ov_industry_drop(x.get('name') or '') or ov_industry_drop(x.get('deal') or ''):
                    _ov_indrop[0] += 1
                    continue
                odi.append({'own': x.get('owner') or '', 'geo': x.get('geo') or '',
                            'nm': x.get('name') or '', 'act': x.get('act') or '',
                            'tier': x.get('tier') or '', 'why': x.get('why') or '',
                            'd': x.get('date') or '', 'usd': x.get('usd'),
                            'mt': x.get('moneyTxt') or '', 'deal': x.get('deal') or '',
                            'code': x.get('code') or '',
                            # §5.71（2026-11-19 用户指出「已备案不能跳转」）：
                            # 公示详情链接（tzxm itemList 反查 uuid+sendid 拼出），
                            # 存量 23 条已回填 22 条；新数据由 crawl_invest 存 uuid 后可直拼
                            'url': x.get('url') or ''})
            odi.sort(key=lambda y: y['d'], reverse=True)
        except Exception as e:
            print('  ⚠ 备案读取失败：%s' % e)
    print('  海外速览 %d 条 / 出海备案 %d 条（行业过滤剔除 %d 条）'
          % (len(flash), len(odi), _ov_indrop[0]))
    return flash, odi


_OVS_FLASH, _OVS_ODI = _load_oversea_extra()

# 2026-11-26 用户确认三栏边界：政策 / 项目 / 竞争情报。
# 原始采集不删，仅在展示产物中路由；①库 judge 不参与新闻栏目判定。
from news_rules import route_trends, clean_digest
TRENDS, PROJECT_NEWS, TREND_ARCHIVE = route_trends(TRENDS)
_digest_items, DIGEST_ARCHIVE = clean_digest(digest.get('items', []), IND.get('competitors', []))
digest = dict(digest, items=_digest_items, archived=len(DIGEST_ARCHIVE))
NEWS_ROUTE = {'policy': len(TRENDS), 'project': len(PROJECT_NEWS),
              'trendArchived': len(TREND_ARCHIVE), 'digestArchived': len(DIGEST_ARCHIVE)}
print('新闻路由：政策 %d · 项目 %d · 动态归档 %d；精选 %d · 精选归档 %d' % (
    len(TRENDS), len(PROJECT_NEWS), len(TREND_ARCHIVE), len(_digest_items), len(DIGEST_ARCHIVE)))

data = {
    'metals': {'updated': METALS[0]['date'] if METALS else '',
               'at': _cn_now().strftime('%H:%M') if METALS else '',
               'items': METALS},
    'partners': PARTNERS,
    'overseas': overseas,
    'overseaFlash': _OVS_FLASH,
    'overseaOdi': _OVS_ODI,
    'wechat': wechat,
    'digest': digest,
    'projectNews': PROJECT_NEWS,
    'newsRoute': NEWS_ROUTE,
    'meta': {
        # 页面展示用：真实构建时刻。用户判断“今天有没有更新”只看这个。
        'updated': _build_day,
        'at': _cn_now().strftime('%H:%M'),
        # 溯源用：**库内**最新公告日期（不是构建日，也不是 merged 中间产物）
        # ⚠ 2026-12-03 修：原来写 _latest_weekly，它来自 D（merged.json，含被过滤掉的
        #   条目）。于是出现 dataAsOf=12-02 而库里最新公告=12-01 的矛盾 ——
        #   邮件端 mail_data.py:77 有一致性校验，直接抛 ValueError 整封邮件发不出去
        #   （12-02 就是这么没发的）。本文件 1712 行注释早就写过「这些必须按 brief 口径，
        #   不能用 D」，total/new 都改了，唯独这一项漏改。
        #   现在与 total/new 同口径：取 brief（过完业务规则、真正入库）里的最大公告日期；
        #   brief 为空时回落到原来的 _latest_weekly，不至于变成空串。
        'dataAsOf': _max_day(brief) or _latest_weekly,
        'total': len(brief),          # 入库项目（过完业务规则，纯噪声不进）
        'rawTotal': len(D),           # 原始抓取公告数（过滤前）
        'dropped': _nDrop[0],         # 判为纯噪声剔除的条数
        # ⚠ 下面 these 必须按 brief（过完业务规则、真正入库的）口径统计，不能用 D。
        #   原来写的是 D：2629 条入库、meta.total=2712 却报 483 条带金额，
        #   而列表里只有 460 条有金额 —— 差 23 条正是被 judge 判成纯噪声剔除、
        #   却带着金额的（22 条小额分布式光伏/设备采购 + 1 条光伏 EPC）。
        #   用户点「已公示金额 483 条」去筛，只能筛出 460 条，对不上账。
        'new': sum(1 for r in brief if r.get('_new')),
        # 顶部 KPI 里那几格（在招 / 立项早期 / 主场 / 有色）原来由前端拿「第一页切片」
        # 现算，首屏 items 只有 24~42 条 —— 于是「有色冶炼供能 0」「立项早期 9」这种
        # 数字根本不是全库的，用户一眼看出不对。这里后端按全库算好，前端直接读。
        'nBid': sum(1 for r in brief if r['st'] in ('招标公告', '招标计划')),
        'nEarly': sum(1 for r in brief if r.get('early') or r['st'] in ('立项公示', '招标计划')),
        'nHM': sum(1 for r in brief if r.get('hm')),
        'nYouse': sum(1 for r in brief if r['sg'] == 'youse'),
        'withAmt': sum(1 for r in brief if r.get('amt')),
        'withAmtWin': sum(1 for r in brief
                          if r.get('amt') and (r.get('amtK') or 'win') == 'win'),
        'withWin': sum(1 for r in brief if r.get('win')),
        # brief 里的 amt 已经是「亿元」（amtY），直接求和，别再 /1e8。
        # 这里原来写的是 sum(D)/1e8（D 的 amt 是元），换成 brief 时必须同步改单位，
        # 否则 611 亿会变成 0.0 亿。
        #
        # 2026-11-04 用户确认「金额需要」且要分口径：
        #   amtSum  = 中标/成交/合同价合计（这才是「已公示金额」该有的口径）
        #   invSum  = 项目总投资/投资估算合计（业主打算投多少，不是我们能拿的合同额）
        # 原来把两者混成一个数，611.7 亿里掺了 42.6 亿总投资。
        'amtSum': round(sum(r.get('amt') or 0 for r in brief
                            if (r.get('amtK') or 'win') == 'win'), 1),
        'invSum': round(sum(r.get('amt') or 0 for r in brief
                            if (r.get('amtK') or '') == 'inv'), 1),
        # 必须同时要求 amt 真值：amtK 是按阶段推的，立项公示里有一两条金额为 0
        # 的记录也会带上 amtK='inv'，只按 amtK 计数会比列表多 1 条。
        'withInv': sum(1 for r in brief
                       if r.get('amt') and (r.get('amtK') or '') == 'inv'),
        # bizTop 用 sg（业务分层短码），不是 biz（来源站自己的分类名）。
        # 用 biz 会产出「能源清洁高效利用 / 其他非主业」这类**前端词表里没有**的标签，
        # 点 KPI 那格筛不出东西。refresh_core.py 早就是按 sg + SEG_CN 导出的，
        # 这里对齐它，两边同一套词。
        'bizTop': [[SEG_CN.get(k, k), v] for k, v in
                   Counter(r['sg'] for r in brief).most_common(6)],
        'gradeTop': Counter(r['g'] for r in brief).most_common(),
        'rgTop': Counter(r['rg'] for r in brief).most_common(),
        'stTop': Counter(r['st'] for r in brief).most_common(),
        'subTop': Counter(r['sub'] for r in brief).most_common(40),
        'platTop': Counter(r['p'] for r in brief if r['p']).most_common(20),
    },
    'items': brief,
    'rivals': rivals,
    # 关注门槛说明 + 三栏计数，前端顶栏直接读这个
    # 2026-10-23 补 tenderHm / winHm：前端默认「只看主场业务」，按钮上写 22 而列表只有 10 条，
    # 用户会以为统计造假。这里在构建期算好「主场口径」的条数，前端显示成 22/10，两个数同屏。
    'watch': {
        'amt': WATCH_AMT,
        # 2026-10-23 起 tender/win/lead 全部叠加 iv（找商机严筛）：
        # judge 判不可投的（纯货物/分包施工/管网/后期服务/兼营/不在12层级）不进这三档
        'tender': sum(1 for b in brief if b['bk'] == 'tender' and b['w'] and b.get('iv')),
        'win': sum(1 for b in brief if b['bk'] == 'win' and b['w'] and b.get('iv')),
        'lead': sum(1 for b in brief if b['bk'] == 'lead' and b.get('iv')),
        'tenderAll': sum(1 for b in brief if b['bk'] == 'tender' and b.get('iv')),
        'winAll': sum(1 for b in brief if b['bk'] == 'win' and b.get('iv')),
        'tenderHm': sum(1 for b in brief if b['bk'] == 'tender' and b['w'] and b.get('hm') and b.get('iv')),
        'winHm': sum(1 for b in brief if b['bk'] == 'win' and b['w'] and b.get('hm') and b.get('iv')),
        'all': len(brief),
    },
    'buyers': buyers,
    # 潜在业主：名字/行业像但库里没发过我们这类标，只在「客户与业主」页二级位置简单展示
    'latent': latent,
    'clients': clients,
    # 国内重点客户：从业主库自动筛（采购过热电/供热/环保/新能源且规模够看的）
    'domestic': DOM_TOP,
    'domStat': {'total': len(domestic), 'shown': len(DOM_TOP),
                'S': sum(1 for x in domestic if x['tier'] == 'S'),
                'A': sum(1 for x in domestic if x['tier'] == 'A'),
                'B': sum(1 for x in domestic if x['tier'] == 'B')},
    # 行业动态：非微信原始条目 + 情报精选里的「行业动向/政策资质」（2026-10-19 改）
    # 旧逻辑把微信条目全过滤掉，结果 80 条只剩 25 条、最新停在 09-16——微信渠道堵死后
    # 这个板块等于断粮。现在改用竞对官网采集来的行业动向（带真实直链）补上，
    # 且只取精选层（S/A 级、有摘要），不与下层快讯重复。
    'trends': TRENDS,
    'competitors': IND.get('competitors', []),
    # partners 已在上面用 PARTNERS（含 52 家真实伙伴池）赋过值，
    # 这里绝不能再写 'partners': IND.get('partners', [])——那会用空列表覆盖掉。
    'platforms': platforms,
    # 业主画像 + 供应商关系图谱（2026-10-21，领导意见）：由 build_owner_graph.py 预计算落盘
    'graph': _GRAPH,
}

js = 'window.DATA=' + json.dumps(data, ensure_ascii=False, separators=(',', ':')) + ';'
open(os.path.join(OUT, 'data.js'), 'w', encoding='utf-8').write(js)

# ── 分模块输出（2026-10-21，解决「加载时间太长」）──────────────────────
# 单文件 2.1MB 一次性下完才能渲染首屏。拆成 5 个文件后：
#   data.core.js  顶栏/KPI/口径/平台/行情  —— 首屏必需，约 100KB
#   data.items.js 商机明细 1954 条          —— 商机库渲染必需，约 900KB（最大）
#   data.org.js   同业/业主/客户/图谱        —— 点对应 tab 才加载
#   data.news.js  行业动态/情报/海外/伙伴    —— 点对应 tab 才加载
# 页面先出骨架 + KPI，商机库一到就能看；其他三个点开才拉。
# 同时保留单片 data.js 作为兜底（万一某模块加载失败，回退整包）。
def dump(name, obj):
    s = 'window.DATA_%s=' % name.upper() + json.dumps(obj, ensure_ascii=False, separators=(',', ':')) + ';'
    open(os.path.join(OUT, 'data.%s.js' % name), 'w', encoding='utf-8').write(s)
    return len(s.encode('utf-8'))


# ── items 列式存储（2026-10-21）────────────────────────────────────
# 1954 条记录平均 573 字节，其中近三分之一是重复出现的字段名
# （"url":、"buyer":、"st":…）。改成「字段名只写一次 + 每字段一个数组」后，
# 体积直接掉四成，前端用 packItems() 还原成对象——纯搬运，不丢任何字段。
# 稀疏字段（只有少数记录有的，如 files/org/rng）不参与列式，单独挂到 ext 里，
# 否则会塞进去一堆 null，反而变大。
# 2026-10-21 补 sg/sG/sR/hm：业务分层改造后这四个字段是前端筛选和标签的依据，
# 漏加进白名单的直接后果是「业务分层筛选器为空、卡片全被过滤掉」——
# 白名单是列式打包的唯一入口，加了 brief 字段必须同步加这里。
ITEM_COLS = ['id', 't', 'st', 'g', 'sg', 'sG', 'sR', 'hm', 'ind', 'rg', 'city', 'buyer', 'win',
             'amt', 'amtK', 'amtTxt', 'd', 'dl', 'p', 'url', 'mode', 'snip', 'sc', 'nw',
             'early', 'expect', 'bk', 'w', 'linkbad', 'iv', 'dp']
_its = data['items']
_cols = {k: [] for k in ITEM_COLS}
_ext = {}
for _i, _x in enumerate(_its):
    for _k in ITEM_COLS:
        _cols[_k].append(_x.get(_k))
    # 稀疏字段：只记非空的，键是行号
    # 2026-11-18 补 stale：立项线索状态推进机制（§5.62）——>2 年无后续的
    # 死线索标 stale=1，前端灰显置底。判定在服务端（口径红线），前端只读。
    for _k in ('hist', 'files', 'org', 'rp', 'sh', 'stale'):
        _v = _x.get(_k)
        if _v:
            _ext.setdefault(_k, {})[str(_i)] = _v


# 全量明细分块（2026-10-21 三轮提速）
# 一开始把全量 1954 条塞进一个 data.items.all.js（1.27MB / gzip 275KB）。
# 实测在弱网（沙箱到 GitHub Pages 只有 ~15KB/s）下要下一分半——这不是文件写错了，
# 是单文件太大在高延迟链路上很吃亏，而且用户点「立项线索」时根本不需要
# 「全部」库里那 1550 条无关记录。改成按用途切块，点到哪块拉哪块：
#   chunk-0  能投的标 + 已出结果 的关注档（首屏，已单独输出在 data.items.js）
#   chunk-1  立项线索（637 条）—— 用户点「💡 立项线索」才拉
#   chunk-2  全部库其余部分 —— 用户点「全部」或搜索时才拉
# 每块用同一个 _cols 结构，前端 packItems 直接吃，不需要额外对齐逻辑。
CHUNK_DEFS = [
    ('lead', lambda x: x.get('bk') == 'lead'),
    ('rest', lambda x: x.get('bk') not in ('lead',) and not (x.get('w') and x.get('bk') in ('tender', 'win'))),
]


def dump_item_chunks():
    total = 0
    meta = []
    for name, fn in CHUNK_DEFS:
        idx = [i for i, x in enumerate(_its) if fn(x)]
        if not idx:
            continue
        cc = {k: [_cols[k][i] for i in idx] for k in ITEM_COLS}
        ee = {}
        for k, m in _ext.items():
            for pos, i in enumerate(idx):
                if str(i) in m:
                    ee.setdefault(k, {})[str(pos)] = m[str(i)]
        body = ('window.DATA_CHUNK=' +
                json.dumps({'cols': cc, 'ext': ee, 'n': len(idx), 'order': idx},
                           ensure_ascii=False, separators=(',', ':')) + ';')
        fnm = 'data.chunk-%s.js' % name
        open(os.path.join(OUT, fnm), 'w', encoding='utf-8').write(body)
        sz = len(body.encode('utf-8'))
        total += sz
        meta.append({'name': name, 'file': fnm, 'n': len(idx), 'kb': round(sz / 1024)})
        print('  分块 %-5s %4d 条 %6.0f KB' % (name, len(idx), sz / 1024))
    return total, meta


# ── 首屏明细切片（2026-10-21 二轮提速）──────────────────────────────
# 实测（Playwright 限速 4Mbps）：首屏 3.2 秒里渲染只占 25ms，剩下全是下载 1.27MB。
# 而首屏默认只看「📋 能投的标 / 🏁 已出结果」两个关注库，共约 400 条，
# 另外 1550 条（立项线索 + 全部库）要用户主动点才看得到。
# 所以把明细拆两份：
#   data.items.js       首屏 400 条关注档（约 280KB，gzip 后 ~60KB）—— 阻塞首屏
#   data.items.all.js   全量 1954 条 —— 空闲时预取，点「立项线索/全部」时若还没到就等它
# 索引对不上是致命的（ext 里按行号挂 sparse 字段），所以 all 文件里存全量、
# 首屏文件里存同一批行号的对象，靠 order 数组把「首屏行号 → 全量行号」映射回去。
def dump_items_split():
    keep = [i for i, x in enumerate(_its) if x.get('w') or x.get('bk') == 'lead']
    # 首屏库 = 能投的标 + 已出结果 里的关注档（不含立项线索，立项线索量大且不急着看）
    keep = [i for i in keep if _its[i].get('bk') in ('tender', 'win')]
    sub_cols = {k: [_cols[k][i] for i in keep] for k in ITEM_COLS}
    sub_ext = {}
    for k, m in _ext.items():
        for pos, i in enumerate(keep):
            if str(i) in m:
                sub_ext.setdefault(k, {})[str(pos)] = m[str(i)]
    head = {'cols': sub_cols, 'ext': sub_ext, 'n': len(keep), 'order': keep, 'total': len(_its)}
    s = ('window.DATA_ITEMS=' + json.dumps(head, ensure_ascii=False, separators=(',', ':')) + ';')
    open(os.path.join(OUT, 'data.items.js'), 'w', encoding='utf-8').write(s)
    print('首屏明细 %d 条 / 全量 %d 条' % (len(keep), len(_its)))
    return len(s.encode('utf-8'))


# 2026-10-23 事故修复：dump_items_split() 定义了却从没被调用，
# data.items.js（首屏 42 条切片）停留在 10-21 的旧文件——首屏用户看到的
# 「能投的标 / 已出结果」一直是两天前的数据，只有点「立项线索 / 全部」
# 触发 chunk 懒加载才是新的。现在构建期显式调用一次。
dump_items_split()

# 2026-10-24 对手/业主「全网业绩库」：crawl_rival_perf.py 单独采集，
# 物理隔离进 data.rivalperf.js（window.DATA_RIVALPERF），绝不混入找商机库
def _rname_norm(s):
    return re.sub(r'[（）()；;\s，,]', '', s or '')

try:
    # ⚠ 2026-10-26 踩的坑：merge_awards.py 写的是 rival_perf.json.gz，而这里只读
    #    riveval_perf.json（未压缩），结果「扫了 9000 条公告、合并进去 294 条业绩」
    #    全落在 .gz 里，页面一条都没变（本地 452 家 vs 线上 450 家）。两个格式都认。
    _rp = None
    for _rpf in (os.path.join(ROOT, 'raw', 'rival_perf.json.gz'),
                 os.path.join(ROOT, 'raw', 'rival_perf.json')):
        if os.path.exists(_rpf):
            if _rpf.endswith('.gz'):
                import gzip as _gz
                _rp = json.load(_gz.open(_rpf, 'rt', encoding='utf-8'))
            else:
                _rp = json.load(open(_rpf, encoding='utf-8'))
            break
    _rp = _rp or {}
    _db = _rp.get('db') or {}
    # ── 城市全生命周期并网（南通 + 安徽，多城市模板）──────────
    # ① 中标/合同/业主归档 → 各单位「全网业绩」追加条目
    # ② 候选人公示 → 「评标出场记录」（南通有详情才有 cands）
    # ③ 安徽列表标题含单位名（如「G344…淮北矿业…」）→ 业主方业绩
    _nperf = _neval = 0
    for _fn in ('nt_lifecycle.json', 'ah_lifecycle.json', 'js_lifecycle.json'):
        _nt = None
        for _ntf in (os.path.join(ROOT, 'raw', _fn), os.path.join(ROOT, 'raw', _fn + '.gz')):
            if os.path.exists(_ntf):
                import gzip as _gz
                _op = _gz.open if _ntf.endswith('.gz') else open
                _nt = _op(_ntf, 'rt' if _ntf.endswith('.gz') else 'r', encoding='utf-8' if _ntf.endswith('.gz') else 'utf-8')
                _nt = json.load(_nt).get('items') or []
                break
        if _nt is None:
            continue
        _plat = ('南通市公共资源交易平台' if _fn.startswith('nt_')
                 else '安徽省公共资源交易监管平台' if _fn.startswith('ah_')
                 else '江苏省公共资源交易平台')
        _rgv = ('南通' if _fn.startswith('nt_')
                else '安徽' if _fn.startswith('ah_') else '江苏')
        _norms = {k: _rname_norm(k) for k in _db}
        for _x in _nt:
            _det = _x.get('detail') or {}
            _date = _x.get('d') or ''
            _title = _x.get('t') or ''
            _row = {'t': _title, 'd': _date, 'rg': _rgv,
                    'p': _plat, 'url': _x.get('url')}
            _cands = _det.get('cands') or []
            _winner = _rname_norm(_det.get('win') or (_cands[0]['n'] if _cands else ''))
            for _nm, _rec in _db.items():
                _kn = _norms[_nm]
                if not _kn or len(_kn) < 5:
                    continue
                _hit = ''
                if _winner and (_kn in _winner or _winner in _kn):
                    _hit = 'win'
                elif _kn in _rname_norm(_det.get('buyer') or ''):
                    _hit = 'buyer'
                # 安徽：没有详情，靠标题匹配（业主名通常在公告标题里）
                if not _hit and not _fn.startswith('nt_') and _kn in _rname_norm(_title):
                    _hit = 'title'
                if _hit:
                    _ex = dict(_row)
                    _seen = {i['t'] for i in _rec.get('items') or []}
                    if _title and _title not in _seen:
                        _rec.setdefault('items', []).append(_ex)
                        _rec['n'] = len(_rec['items'])
                        _nperf += 1
                # ② 评标出场（含没中的）：cat=cand 才有 cands
                if _x.get('cat') == 'cand' and _cands:
                    for _ci, _c in enumerate(_cands):
                        _cn = _rname_norm(_c.get('n') or '')
                        _parts = [_cn] + [_rname_norm(p) for p in re.split(r'[;；]', _c.get('n') or '')]
                        if any(_kn in p or p in _kn for p in _parts if len(p) >= 5):
                            _rec.setdefault('eval', []).append({
                                't': _title, 'd': _date, 'url': _x.get('url'),
                                'rank': _det.get('win') and (_ci + 1) or 0,
                                'won': 1 if (_winner and (_kn in _winner or _winner in _kn)) else 0,
                                'quote': _c.get('quote') or 0,
                                'win_amt': _det.get('win_amt') or 0,
                                'control': _det.get('control') or 0,
                                'nCands': len(_cands),
                            })
                            _neval += 1
                            break
        print('并网[%s]: 累计业绩 +%d, 评标出场 +%d' % (_fn, _nperf, _neval))

    # ── 全量库回填业绩（2026-10-27 补）────────────────────────────────
    # ⚠ 用户抓到「马鞍山钢铁画像里一条业绩都没有」：并网只从 3 个 lifecycle 文件读，
    #   而 merged.json（我们自己扫出来的 3486 条全量库）从来没回灌进业绩库。
    #   结果 452 家里 33 家 n=0，其中 28 家在 merged.json 里明明躺着记录。
    #   业主(kind=owner)只回填它作为 buyer 的**发包**记录；对手(rival)只回填**中标**记录，
    #   不能混——对手当业主发的包不是它的业绩。
    _mg_all = None
    for _mf in (os.path.join(ROOT, 'merged.json'), os.path.join(RAW, 'merged.json')):
        if os.path.exists(_mf):
            try:
                _mg_all = json.load(open(_mf, encoding='utf-8'))
            except Exception:
                _mg_all = None
            break
    _nback = 0
    if _mg_all:
        # 归一化只算一次：452×3486 全量比对会跑 157 万次正则，太慢
        _mg_idx = [(_rname_norm(_r.get('buyer') or ''),
                    _rname_norm(_r.get('win') or ''),
                    _rname_norm(_r.get('t') or ''), _r) for _r in _mg_all]
        for _nm, _rec in _db.items():
            _kn = _rname_norm(_rec.get('kw') or _nm)
            if len(_kn) < 4:
                continue
            _isown = (_rec.get('kind') == 'owner')
            _have = {_rname_norm(i.get('t')) for i in (_rec.get('items') or [])}
            for _nb, _nw, _nt, _r in _mg_idx:
                if not _nt or _nt in _have:
                    continue
                if _kn not in (_nb if _isown else _nw):
                    continue
                _rec.setdefault('items', []).append({
                    't': _r.get('t') or '', 'd': _r.get('d') or '',
                    'rg': _r.get('rg') or '', 'p': _r.get('p') or '',
                    'url': _r.get('url') or '', 'amt': _r.get('amt') or 0,
                    'owner': _r.get('buyer') or '', 'win': _r.get('win') or '',
                    'src': 'merged',
                })
                _have.add(_nt)
                _nback += 1
            _rec['n'] = len(_rec.get('items') or [])
        print('全量库回填业绩 +%d 条（merged.json 回灌）' % _nback)
    _n = dump('rivalperf', {'updated': _rp.get('updated'), 'db': _db})
    print('rivalperf: %d 家, %.0fKB' % (len(_db), _n / 1024))
except Exception as e:
    print('rival_perf 读取失败(不致命):', e)

_core = {k: data[k] for k in ('meta', 'metals', 'platforms', 'watch', 'domStat') if k in data}
# org 模块再拆一层（2026-10-21 四轮提速）：
# graph（业主图谱 665KB）只有「客户与业主 → 业主图谱」这个子页才用，
# 却跟竞企/伙伴/客户绑在同一个 1.1MB 文件里，打开同业页要先等它下完。
# 单独拆成 data.graph.js，进图谱子页时才拉。
_org = {k: data[k] for k in ('rivals', 'buyers', 'latent', 'domestic', 'competitors',
                             'clients', 'partners') if k in data}
# 单位百科（2026-10-23）：有色设计院 / 化工院 / 中冶系 / 直接对手，共 37 家。
# 用户点名要的——「海外除了找业主还要找合作伙伴」「刚搞营销需要熟悉中冶系」。
# 50KB 跟 org 一起下发，不单独开模块（单独开反而多一次请求）。
_ency_path = os.path.join(ROOT, 'raw', 'units_encyclopedia.json')
if os.path.exists(_ency_path):
    try:
        _org['ency'] = json.load(open(_ency_path, encoding='utf-8'))
        print('单位百科：%d 组 %d 家'
              % (len(_org['ency'].get('groups', [])),
                 sum(len(g.get('units', [])) for g in _org['ency'].get('groups', []))))
    except Exception as _e:
        print('⚠ raw/units_encyclopedia.json 读失败，跳过：', _e)
_graph_mod = {'graph': data['graph']} if 'graph' in data else {}
# 2026-11-04：overseaFlash / overseaOdi 必须进这个白名单，否则文件写得再对，
# 前端也永远读不到（本文件的 dump 只输出白名单里的键）。
_news = {k: data[k] for k in ('trends', 'projectNews', 'newsRoute', 'digest', 'wechat', 'overseas',
                              'overseaFlash', 'overseaOdi') if k in data}
_chunk_total, _chunk_meta = dump_item_chunks()
# 2026-11-27 修复：每日更新连续卡在 5.5「分块元数据不一致」。
# 前端读 core.chunks，闸门 tools/release_manifest.py 读 core.meta.chunks；
# 此前只写根级，meta 里没有 chunks，闸门拿到 lead 声明=None、实际=373，直接判红不推送，
# 于是采集到的数据永远发不出去（线上连续多日停在旧日期）。两处必须同一份真实声明。
if isinstance(data.get('meta'), dict):
    data['meta']['chunks'] = _chunk_meta
_extra = {'chunks': _chunk_meta}
# 四库一平台信用代码（2026-10-22）：只有进「深度档案」才用得上，
# 单独一个模块，不塞进 core——它是 1500 条 × 200 字节，塞 core 会让首屏多等 300KB。
_siku_mod = {}
_siku_path = os.path.join(ROOT, 'raw', 'siku.json')
if os.path.exists(_siku_path):
    try:
        _sk = json.load(open(_siku_path, encoding='utf-8'))
        _siku_mod = {'items': _sk.get('items') or {}, 'updated': _sk.get('updated'),
                     'hit': _sk.get('hit'), 'note': _sk.get('note')}
        print('四库一平台：%d 家已查，命中 %d 家（信用代码）'
              % (len(_siku_mod['items']), _sk.get('hit') or 0))
    except Exception as _e:
        print('⚠ raw/siku.json 读失败，跳过：', _e)
_parts = _chunk_total + dump('core', dict(_core, **_extra)) + dump('org', _org) + dump('news', _news) + dump('graph', _graph_mod) + (dump('siku', _siku_mod) if _siku_mod else 0)

# §5.102 企业出海档案：raw/company_oversea/<企业>.json → data.ovprofile.js
# （window.DATA_OVPROFILE）。业主画像弹窗 openPjDetail 按业主名懒加载匹配展示；
# 档案是线索稿，verify 字段原样带出由前端灰标「待核实」，前端不洗白、不另造结论。
try:
    _co_dir = os.path.join(ROOT, 'raw', 'company_oversea')
    _ovprof = {}
    if os.path.isdir(_co_dir):
        for _fn in sorted(os.listdir(_co_dir)):
            if not _fn.endswith('.json'):
                continue
            try:
                _d = json.load(open(os.path.join(_co_dir, _fn), encoding='utf-8'))
                _ovprof[_d.get('company') or _fn[:-5]] = _d
            except Exception as _e:
                print('⚠ company_oversea/%s 解析失败，跳过：%s' % (_fn, _e))
    _ovprof_js = 'window.DATA_OVPROFILE=' + json.dumps(_ovprof, ensure_ascii=False) + ';'
    open(os.path.join(OUT, 'data.ovprofile.js'), 'w', encoding='utf-8').write(_ovprof_js)
    print('出海档案 data.ovprofile.js：%d 家企业' % len(_ovprof))
except Exception as _e:
    print('⚠ data.ovprofile.js 生成失败：%s' % _e)
print('分模块：core + items(列式) + org + news 合计 %.0f KB（单文件 data.js %.0f KB）'
      % (_parts / 1024, len(js.encode('utf-8')) / 1024))

# 同步更新 index.html 里的 data.js 版本参数（浏览器缓存强制失效）
# 2026-10-21 改成 defer 加载后，版本号就在 script 标签的 src 上。
import time as _time
_ver = _time.strftime('%Y%m%d%H%M')
html_path = os.path.join(OUT, 'index.html')
if os.path.exists(html_path):
    h = open(html_path, encoding='utf-8').read()
    # 版本号同时覆盖 data.js 以及分模块的 data.xxx.js
    h2 = re.sub(r"var VER='\?v=[\w_]*';", "var VER='?v=%s';" % _ver, h)
    h2 = re.sub(r'data\.(?:js|core\.js|items(?:\.all)?\.js|org\.js|news\.js|graph\.js|chunk-[\w-]+\.js)\?v=[\w_]*',
                lambda mm: mm.group(0).split('?')[0] + '?v=' + _ver, h2)
    if 'data.js?v=' not in h2:
        h2 = h2.replace('src="data.js"', 'src="data.js?v=' + _ver + '"')
    open(html_path, 'w', encoding='utf-8').write(h2)
    print('index.html 版本参数 → v=%s' % _ver)

print(f"data.js  {len(js)/1024:.0f} KB")
print(f"明细 {len(brief)} · 竞争对手 {len(rivals)}（另有 {_long_tail} 家仅 1 次小单未入榜） · 业主 {len(buyers)} · 客户 {len(clients)}")
print(f"行业动态 {len(data['trends'])} · 竞企档案 {len(data['competitors'])} · 平台 {len(data['platforms'])}")
print('\n== 竞争对手 TOP12（按中标次数）==')
for x in rivals[:12]:
    print(f"  {x['n']:>3}次 {x['amt']:>7.2f}亿  {x['name'][:34]:<34} {x['main']}")
print('\n== 业主 TOP10 ==')
for x in buyers[:10]:
    print(f"  {x['n']:>3}条 {x['amt']:>7.2f}亿  {x['name'][:36]}")
print('\n== 客户命中 TOP12 ==')
for x in clients[:12]:
    print(f"  {x['n']:>3}条 {x['amt']:>7.2f}亿  {x['name'][:30]:<30} {x['rg']}")

# ── F30 过滤自检输出（2026-11-05 第 2 批）──────────────────────────────
# 只读统计。下一次全量重建（update_weekly.py）时，这段会把「命中哪条规则删了多少条」
# 直接打进构建日志；要立刻看当前库的自检结果，跑 filter_audit.py（同样只读）。
print('\n== 过滤自检 F30（本次构建 · 只读统计 · 不改数据）==')
print('  原始 %d 条 → judge 纯噪声剔除 %d 条 / semantic_drop 判删剔除 %d 条 → 入库 %d 条'
      % (len(D), _dropJudge[0], sum(_dropSem.values()), len(brief)))
for _c, _n in _dropSem.most_common():
    print('    %-5s %4d 条  %s' % (_c, _n, _dropSemWhy.get(_c, '')[:52]))
if _keepGuard:
    print('  护栏保住（未删）：' + ' / '.join('%s %d 条' % (k, v) for k, v in _keepGuard.most_common()))
print('  ⚠ 自检 ≠ 删除清单：当前库历史条目按用户裁决留库，本脚本不执行任何删除。')
print('  ⚠ 唯一规则源 biz_rules.py；护栏 W/W2/W3/W4 先判，12 条删除规则全启用。')
