#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把各平台采集到的原始数据组装成看板数据 data/index.json 与 data/daily/*.json

数据来源（按浏览器分工）：
  Edge   : 公众号 智研圆桌、小红书 小鹿、知乎 老学长
  Chrome : 公众号 教研前线、抖音 豆豆、小红书 柠檬、视频号 柠檬科研笔记
"""
import json, os, re, datetime, sys, urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(BASE)
DATA = os.path.join(ROOT, 'data')
DAILY = os.path.join(DATA, 'daily')

TODAY = datetime.date.today()
WD = {'一': 0, '二': 1, '三': 2, '四': 3, '五': 4, '六': 5, '日': 6}
FLOOR = (TODAY - datetime.timedelta(days=9)).isoformat()   # 只保留最近 7 天

# ★2026-11-20：记录「小红书内容没有真链」的条目，组装完统一提示，
#   方便用主页页态法（技能 xhs-note-links）定向补采。
MISSING_XHS_LINKS = []

PLATFORMS = ['wechat_mp', 'xiaohongshu', 'douyin', 'zhihu', 'channels']
PF_CN = {'wechat_mp': '公众号', 'xiaohongshu': '小红书', 'douyin': '抖音',
         'zhihu': '知乎', 'channels': '视频号'}

# 私域量：小裂变 SCRM 查询结果（按 成员 × 平台 × 日期）
SCRM_DIR = r'/path/to/local'
PF_MAP = {'小红书': 'xiaohongshu', '公众号': 'wechat_mp', '知乎': 'zhihu',
          '抖音': 'douyin', '视频号': 'channels'}
# 私域量只统计这个成员（用户 2026-11-09 明确要求：只要青亮一个人的）
SCRM_MEMBER = '青亮'


def load_scrm():
    """返回 {date: {'total': N, 'byPlatform': {platform: count}}}
    只统计青亮本人名下的新增客户（用户 2026-11-09 明确要求）。
    """
    out = {}
    if not os.path.isdir(SCRM_DIR):
        return out
    for fn in os.listdir(SCRM_DIR):
        m = re.match(r'_scrm_query_(\d{4}-\d{2}-\d{2})\.json$', fn)
        if not m:
            continue
        day = m.group(1)
        if day < FLOOR:
            continue
        try:
            d = json.load(open(os.path.join(SCRM_DIR, fn), encoding='utf-8'))
        except Exception:
            continue
        by = {}
        for r in d.get('platformDaily') or []:
            if (r.get('member') or '').strip() != SCRM_MEMBER:
                continue
            pk = PF_MAP.get(r.get('platform'))
            if not pk:
                continue
            by[pk] = by.get(pk, 0) + (r.get('customerCount') or 0)
        total = sum(by.values())
        out[day] = {'total': total, 'byPlatform': by}
    return out


def read_json(name):
    p = os.path.join(BASE, name)
    if not os.path.exists(p):
        return None
    s = open(p, encoding='utf-8').read().strip()
    if not s:
        return None
    # bsk 输出可能混入版本提示行，截到第一个 {
    i = s.find('{')
    if i > 0:
        s = s[i:]
    try:
        d = json.loads(s)
        if isinstance(d, str):
            d = json.loads(d)
        return d
    except Exception:
        return None


def to_int(v):
    if v is None:
        return None
    s = str(v).replace(',', '').replace('%', '').strip()
    if s in ('-', '', '——'):
        return None
    try:
        return int(float(s))
    except Exception:
        return None


def cn_time(t):
    """今天 12:02 / 昨天 20:00 / 星期六 20:00 / 11月6日 -> (date, hh:mm)"""
    if not t:
        return None, None
    t = t.strip()
    m = re.match(r'^(今天|昨天|前天)\s*(\d{1,2}):(\d{2})', t)
    if m:
        off = {'今天': 0, '昨天': 1, '前天': 2}[m.group(1)]
        return (TODAY - datetime.timedelta(days=off)).isoformat(), '%02d:%02d' % (int(m.group(2)), int(m.group(3)))
    m = re.match(r'^星期([一二三四五六日])\s*(\d{1,2}):(\d{2})', t)
    if m:
        delta = (TODAY.weekday() - WD[m.group(1)]) % 7 or 7
        return (TODAY - datetime.timedelta(days=delta)).isoformat(), '%02d:%02d' % (int(m.group(2)), int(m.group(3)))
    m = re.match(r'^(\d{1,2})月(\d{1,2})日', t)
    if m:
        y = TODAY.year
        d = datetime.date(y, int(m.group(1)), int(m.group(2)))
        if d > TODAY:
            d = datetime.date(y - 1, int(m.group(1)), int(m.group(2)))
        return d.isoformat(), None
    return None, None


def ts_date(ts):
    try:
        return datetime.datetime.fromtimestamp(int(ts)).strftime('%Y-%m-%d %H:%M')
    except Exception:
        return None


HASH_SP = re.compile(r'\s+#')
HASH_END = re.compile(r'#\s*$')


def strip_topics(title):
    """标题只留主体，去掉尾部的 #话题（2026-11-16 用户要求，采集端一律不带话题）。"""
    t = (title or '').strip()
    if not t or '#' not in t:
        return t
    m = HASH_SP.search(t)
    if m and m.start() > 0:
        return re.sub(r'\s{2,}', ' ', HASH_END.sub('', t[:m.start()]).strip())
    i = t.find('#')
    if i >= 4:
        return re.sub(r'\s{2,}', ' ', HASH_END.sub('', t[:i]).strip())
    return t


def content(cid, title, ptime, typ, views, likes, comments, collects, shares, follows, url):
    return {
        'id': str(cid), 'title': strip_topics(title)[:120], 'publishTime': ptime, 'type': typ,
        'views': views, 'likes': likes, 'comments': comments, 'collects': collects,
        'shares': shares, 'follows': follows, 'url': url or ''
    }


# ---------------- 公众号 ----------------
def parse_mp_list(rows):
    """通用：公众号近期发表 -> {date: [contents]}"""
    by = {}
    for r in rows or []:
        d, hm = cn_time(r.get('time'))
        if not d:
            continue
        if d < FLOOR:
            continue
        c = content(
            (r.get('url') or '').rstrip('/').split('/')[-1] or abs(hash(r.get('title') or '')),
            (r.get('title') or '').replace('原创', '').strip(),
            d + ' ' + (hm or '00:00'), 'article',
            to_int(r.get('views')), to_int(r.get('likes')), to_int(r.get('comments')),
            to_int(r.get('rec')), to_int(r.get('shares')), None, r.get('url'))
        by.setdefault(d, []).append(c)
    return by


def drop_dead_contents(days):
    """已删除的内容不计入统计（用户 2026-11-21：「已经删除的内容就不要统计了」）。

    公众号的文章被发布者删除后，后台「内容分析」列表**仍然保留它和历史数据**，
    所以每轮采集都会把它重新写回来；只能靠 scripts/_mp_dead.json 显式过滤。
    判定方式见 scripts/COLLECT.md §11.5（打开文章页看到「该内容已被发布者删除」）。
    """
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_mp_dead.json')
    if not os.path.exists(p):
        return
    try:
        dead = json.load(open(p, encoding='utf-8'))
    except Exception:
        return
    if not dead:
        return
    for day in days.values():
        for a in day.get('accounts', []):
            keep = []
            for c in a.get('contents', []):
                hit = False
                for r in dead:
                    if r.get('date') != day.get('date'):
                        continue
                    if r.get('account') and r['account'] != a.get('accountId'):
                        continue
                    t = (r.get('title') or '')[:12]
                    if t and (c.get('title') or '')[:12] == t:
                        hit = True
                        break
                if hit:
                    print('  跳过已删除内容 %s %s：%s' % (day.get('date'), a.get('accountId'),
                                                       (c.get('title') or '')[:24]))
                else:
                    keep.append(c)
            if len(keep) != len(a.get('contents') or []):
                a['contents'] = keep
                a['postCount'] = len(keep)


def build_mp_from_content(fn, list_rows, links_fn=None, detail_fn=None):
    """以「内容分析 daily_v2」为主（含逐篇涨粉），用已发表列补链接、首页补点赞/留言"""
    d = read_json(fn) or {}
    # 同名文章可能跨天重复（例如同一标题连发两天），一律按「标题 + 日期」精确配对
    extra = {}
    for r in list_rows or []:
        t = (r.get('title') or '').replace('原创', '').strip()
        if t:
            rd, _ = cn_time(r.get('time'))
            extra[(t, rd)] = r
    link_map = {}
    if links_fn:
        lk = read_json(links_fn) or {}
        lrows = lk if isinstance(lk, list) else (lk.get('rows') or [])
        for r in lrows:
            t = (r.get('title') or '').strip()
            if not t or not r.get('link'):
                continue
            ld = None
            if r.get('ct'):
                try:
                    ld = datetime.datetime.fromtimestamp(int(r['ct'])).strftime('%Y-%m-%d')
                except Exception:
                    ld = None
            link_map.setdefault(t, []).append((ld, r['link']))
    detail_map = {}
    if detail_fn:
        dd = read_json(detail_fn) or {}
        for r in dd.get('rows') or []:
            t = (r.get('t') or '').strip()
            if t:
                detail_map[(t, r.get('d'))] = r

    def pick(pairs, title, day):
        """pairs: [(标题, 日期, 值)]；先同标题同日期，再同标题任一天，最后标题前缀模糊"""
        cands = [p for p in pairs if p[0] and (p[0][:10] == title[:10] or p[0] in title or title in p[0])]
        if not cands:
            return None
        for p in cands:
            if p[1] == day:
                return p[2]
        return cands[0][2]

    by = {}
    for row in d.get('rows') or []:
        day = row.get('date')
        if not day or day < FLOOR:
            continue
        title = (row.get('title') or '').strip()
        url, likes, comments, collects, hm = '', None, None, None, '00:00'
        views = to_int(row.get('read'))
        shares = to_int(row.get('share'))
        fans = to_int(row.get('fans'))
        det = pick([(t, dd, r) for (t, dd), r in detail_map.items()], title, day)
        if det:
            likes = det.get('like')
            comments = det.get('cm')
            collects = det.get('col')
            if det.get('sh') is not None:
                shares = det['sh']
            # 阅读以「内容分析 daily_v2」列表为准（后台官方「阅读」列）；
            # 详情接口的 read_uv 与列表偶有差异（2026-11-21 实测 454 vs 433、206 vs 129），
            # 只在列表缺值时才拿它兜底，避免把用户已看到的数字改掉。
            if (views is None or views == 0) and det.get('read'):
                views = det['read']
            if det.get('fans') is not None:
                fans = det['fans']
        url = pick([(t, ld, u) for t, lst in link_map.items() for (ld, u) in lst], title, day) or ''
        ex = pick([(t, rd, r) for (t, rd), r in extra.items()], title, day)
        if ex:
            if not url:
                url = ex.get('url') or ''
            if likes is None:
                likes = to_int(ex.get('likes'))
            if comments is None:
                comments = to_int(ex.get('comments'))
            if collects is None:
                collects = to_int(ex.get('rec'))
            _, thm = cn_time(ex.get('time'))
            if thm:
                hm = thm
        c = content(abs(hash(title + day)), title, day + ' ' + hm, 'article',
                    views, likes, comments, collects,
                    shares, fans, url)
        by.setdefault(day, []).append(c)
    return by


def build_mp_ahp():
    d = read_json('_mp_raw2.txt') or {}
    rows = d if isinstance(d, list) else (d.get('rows') or [])
    head = read_json('_mp_head.txt') or {}
    by = build_mp_from_content('_mp_content_ahp.json', rows, '_mp_links_ahp.txt', '_mp_detail_ahp.json')
    if not by:
        by = parse_mp_list(rows)
    total = to_int(head.get('total'))
    net = to_int(head.get('yFollow'))
    y = (TODAY - datetime.timedelta(days=1)).isoformat()
    return 'mp_ahp', '智研圆桌', 'wechat_mp', by, total, net, y


def build_mp_jxy():
    d = read_json('_mp_jxy.txt') or {}
    by = build_mp_from_content('_mp_content_jxy.json', d.get('rows'), '_mp_links_jxy.txt', '_mp_detail_jxy.json')
    if not by:
        by = parse_mp_list(d.get('rows'))
    total = to_int(d.get('total'))
    net = to_int(d.get('yFollow'))
    y = (TODAY - datetime.timedelta(days=1)).isoformat()
    return 'mp_jxy', '教研前线', 'wechat_mp', by, total, net, y


# ---------------- 抖音 ----------------
def build_douyin():
    d = read_json('_dy_chrome.txt') or {}
    items = d.get('items') or []
    fans = dict((k, v) for k, v in (d.get('fansNames') or []))
    total = fans.get('total_fans_cnt')
    net_by_day = {}
    for t in d.get('netTrends') or []:
        dt = t.get('date_time')
        if dt and len(dt) == 8:
            day = '%s-%s-%s' % (dt[:4], dt[4:6], dt[6:])
            net_by_day[day] = t.get('value')

    by = {}
    for it in items:
        pt = ts_date(it.get('ct'))
        if not pt or pt[:10] < FLOOR:
            continue
        c = content(it.get('id'), it.get('desc'), pt, 'video',
                    to_int(it.get('v')), to_int(it.get('lk')), to_int(it.get('cm')),
                    to_int(it.get('fv')), to_int(it.get('sh')), to_int(it.get('sub')),
                    'https://www.douyin.com/video/%s' % it.get('id'))
        by.setdefault(pt[:10], []).append(c)
    return 'dy_aidou', '豆豆', 'douyin', by, total, net_by_day, TODAY.isoformat()


# ---------------- 知乎 ----------------
def build_zhihu():
    d = read_json('_zh_data.txt') or {}
    by = {}
    for r in d.get('rows') or []:
        pt = ts_date(r.get('ct'))
        if not pt or pt[:10] < FLOOR:
            continue
        typ = {'article': 'article', 'answer': 'answer', 'pin': 'pin', 'video': 'video'}.get(r.get('t'), r.get('t') or 'content')
        cid = r.get('id')
        if not cid:
            url = ''
        elif typ == 'answer':
            url = 'https://www.zhihu.com/answer/%s' % cid
        elif typ == 'article':
            url = 'https://zhuanlan.zhihu.com/p/%s' % cid
        elif typ == 'video':
            url = 'https://www.zhihu.com/zvideo/%s' % cid
        elif typ == 'pin':
            url = 'https://www.zhihu.com/pin/%s' % cid
        else:
            url = ''
        # 知乎 reaction：read_count=阅读、vote_up_count=赞同(v)、collect_count=收藏(col)、comment_count=评论(cm)
        # ★2026-11-16 修正：原来拿 v(赞同) 当阅读量，导致互动率算出 1266% 这种数（分母被压成千位数以下）
        rz_read = to_int(r.get('read'))
        rz_views = rz_read if rz_read else (to_int(r.get('pv')) or 0)
        c = content(cid or abs(hash(str(r.get('title')) + str(r.get('ct')))),
                    r.get('title') or '（回答）', pt, typ,
                    rz_views,
                    to_int(r.get('lk')), to_int(r.get('cm')), to_int(r.get('col')),
                    None, None, url)
        by.setdefault(pt[:10], []).append(c)
    return 'zh_mingren', '老学长', 'zhihu', by, None, {}, None


# ---------------- 小红书 ----------------
def load_xhs_links(fn):
    """主页抓到的 {标题: 真实笔记链接}"""
    d = read_json(fn) or {}
    out = {}
    for r in d.get('rows') or []:
        t = (r.get('title') or '').strip()
        h = r.get('href') or ''
        if t and h:
            out[t] = h
    return out


def _xhs_id_date(href):
    """note_id 前 8 位十六进制 = 笔记创建时间戳（2026-11-28 新增护栏，同 fix_xhs_links.py）。"""
    m = re.search(r'/explore/([0-9a-fA-F]{8})', href or '')
    if not m:
        return None
    try:
        return datetime.datetime.fromtimestamp(int(m.group(1), 16)).strftime('%Y-%m-%d')
    except Exception:
        return None


def match_link(title, links, day=None):
    if not links or not title:
        return None
    cands = []
    if title in links:
        cands.append(links[title])
    key = title[:10]
    for k, v in links.items():
        if (k[:10] == key or (len(key) >= 6 and key in k)) and v not in cands:
            cands.append(v)
    if not cands:
        return None
    # 同标题常被反复重发，note_id 日期对不上（>1 天）的一律不认，宁可留纯文本
    for v in cands:
        nd = _xhs_id_date(v)
        if not nd or not day:
            return v
        try:
            if abs((datetime.datetime.strptime(nd, '%Y-%m-%d')
                    - datetime.datetime.strptime(day, '%Y-%m-%d')).days) <= 1:
                return v
        except Exception:
            return v
    return None


def parse_xhs(rows, acc_id, name, links=None):
    """row: 标题+发布于YYYY-MM-DD HH:MM ~ 曝光 ~ 观看 ~ 点击率 ~ 点赞 ~ 评论 ~ 收藏 ~ 涨粉 ~ 分享 ~ 时长 ~ 弹幕 ~ 操作"""
    links = links or {}
    by = {}
    fan_sum = {}
    for line in rows or []:
        p = line.split('~')
        if len(p) < 9:
            continue
        m = re.search(r'发布于\s*(\d{4}-\d{2}-\d{2})\s*(\d{2}:\d{2})?', p[0])
        if not m:
            continue
        day = m.group(1)
        if day < FLOOR:
            continue
        title = re.sub(r'发布于.*$', '', p[0]).strip()
        views = to_int(p[2]) if to_int(p[2]) is not None else to_int(p[1])
        # ★2026-11-20 用户要求：链接只用「主页页态法」（技能 xhs-note-links / collect_xhs_profile.py）采的真链。
        #   旧的「搜索法兜底」（search_result?keyword=）会生成打不开的假链，已彻底删除。
        #   取不到真链 → 标题留纯文本（url 为空），并在采集日志里报出缺哪几条，等下次重采补。
        url = match_link(title, links, day) or ''
        if title and not url:
            MISSING_XHS_LINKS.append((name, title))
        c = content(abs(hash(title + day)), title, day + ' ' + (m.group(2) or '00:00'), 'note',
                    views, to_int(p[4]), to_int(p[5]), to_int(p[6]), to_int(p[8]), to_int(p[7]), url)
        by.setdefault(day, []).append(c)
        fan_sum[day] = fan_sum.get(day, 0) + (to_int(p[7]) or 0)
    return by, fan_sum


def build_xhs_yangyang():
    d = read_json('_xhs_raw.txt') or {}
    by, fs = parse_xhs(d.get('rows'), 'xhs_yangyang', '小鹿来了', load_xhs_links('_xhs_links_yy.txt'))
    # 账号净增只认 fans 接口 / 涨粉数据页，笔记「涨粉」列只作单篇 follows，不当账号净增
    return 'xhs_yangyang', '小鹿来了', 'xiaohongshu', by, 8833, {}, TODAY.isoformat()


def build_xhs_susu():
    d = read_json('_xhs_susu.txt') or {}
    by, fs = parse_xhs(d.get('rows'), 'xhs_susu', '柠檬', load_xhs_links('_xhs_links_susu.txt'))
    return 'xhs_susu', '柠檬', 'xiaohongshu', by, 105, {}, TODAY.isoformat()


def build_xhs_paipai():
    d = read_json('_xhs_paipai.txt') or {}
    by, fs = parse_xhs(d.get('rows'), 'xhs_paipai', '学术志考博-阿柚学长', load_xhs_links('_xhs_links_pp.txt'))
    # 后台只显示「2.1万」，取不到精确值 → 按 21000 估算并标记
    return 'xhs_paipai', '学术志考博-阿柚学长', 'xiaohongshu', by, 21000, {}, TODAY.isoformat()


# ---------------- 视频号 ----------------
def build_channels():
    d = read_json('_ch_single.txt') or {}
    # 视频号没有公开外链，只能在「视频管理 → 分享 → 复制视频链接」手工拿 https://weixin.qq.com/sph/<code>
    # 攒在 _ch_links.txt（{rows:[{title, href}]}）里，按标题匹配
    ch_links = {}
    _cl = read_json('_ch_links.txt') or {}
    for r in _cl.get('rows') or []:
        t = (r.get('title') or '').strip()
        h = r.get('href') or ''
        if t and h:
            ch_links[t] = h

    def ch_link(title):
        if not ch_links:
            return ''
        if title in ch_links:
            return ch_links[title]
        key = title[:10]
        for k, v in ch_links.items():
            if k[:10] == key or (len(key) >= 6 and key in k):
                return v
        return ''

    by = {}
    for line in d.get('rows') or []:
        p = line.split('~')
        if len(p) < 10 or not re.match(r'^\d{4}/\d{2}/\d{2}$', p[1] or ''):
            continue
        day = p[1].replace('/', '-')
        if day < FLOOR:
            continue
        title = p[0].strip()
        # ★2026-11-20：链接按**原始标题**（含 #话题）匹配——链接表 _ch_links.txt 存的是采集时的原标题。
        #   入库标题仍走 strip_topics() 截断（用户 2026-11-16 要求），但匹配必须用原标题，
        #   否则「#专利交底书 #专利…」这类标题截断后只剩话题词，匹配不到链接。
        c = content(abs(hash(title + day)), title, day + ' 00:00', 'video',
                    to_int(p[4]), to_int(p[5]), to_int(p[7]), to_int(p[6]), to_int(p[9]), to_int(p[8]), ch_link(title))
        by.setdefault(day, []).append(c)

    # 日汇总（账号级）：时间 ~ 播放 ~ ~ ~ 评论 ~ 分享 ~ 关注
    net_by_day = {}
    p2 = read_json('_ch_probe.txt') or {}
    for line in p2.get('rows') or []:
        q = line.split('~')
        if len(q) < 7 or not re.match(r'^\d{4}/\d{2}/\d{2}$', q[0] or ''):
            continue
        net_by_day[q[0].replace('/', '-')] = to_int(q[6])
    return 'ch_susu', '柠檬科研笔记', 'channels', by, None, net_by_day, None


def load_xhs_fans(fn):
    """小红书粉丝数据页接口：返回 (每日总粉丝, 每日净增, 当前总粉丝)"""
    d = read_json(fn)
    if not d:
        return {}, {}, None
    total = d.get('fans_count')
    fans, net = {}, {}
    for x in d.get('fansList') or []:
        try:
            day = datetime.datetime.fromtimestamp(x['date'] / 1000).strftime('%Y-%m-%d')
            fans[day] = x.get('count')
        except Exception:
            pass
    rise = {datetime.datetime.fromtimestamp(x['date'] / 1000).strftime('%Y-%m-%d'): (x.get('count') or 0)
            for x in (d.get('riseList') or []) if x.get('date')}
    leave = {datetime.datetime.fromtimestamp(x['date'] / 1000).strftime('%Y-%m-%d'): (x.get('count') or 0)
             for x in (d.get('leaveList') or []) if x.get('date')}
    # 净增只保留「总量也有值」的日期，保证 总量变化 ≈ 净增 能勾稽
    for day in set(rise) & set(leave) & set(fans):
        net[day] = rise[day] - leave[day]
    return fans, net, total


# ---------------- 组装 ----------------
def merge_comp(days):
    """Attach completion rate (完播率) from data/comp.json to contents.

    Key format:
      douyin   -> publish time "YYYY-MM-DD HH:MM"
      channels -> "title|YYYY-MM-DD"
    """
    fp = os.path.join(DATA, 'comp.json')
    if not os.path.isfile(fp):
        return 0
    try:
        comp = json.load(open(fp, encoding='utf-8'))
    except Exception:
        return 0
    dy = comp.get('douyin') or {}
    ch = {('%s|%s' % (re.split(r'\s*#', k.split('|')[0].strip())[0].strip()[:40], k.split('|')[-1])): v
          for k, v in (comp.get('channels') or {}).items()}
    n = 0
    for d in days.values():
        for a in d.get('accounts') or []:
            pf = a.get('platform')
            if pf not in ('douyin', 'channels'):
                continue
            for c in a.get('contents') or []:
                k = None
                if pf == 'douyin':
                    k = (c.get('publishTime') or '')[:16]
                    val = dy.get(k)
                else:
                    k = '%s|%s' % (re.split(r'\s*#', (c.get('title') or '').strip())[0].strip()[:40],
                                   (c.get('publishTime') or '')[:10])
                    val = ch.get(k)
                if val is None:
                    continue
                c['comp'] = val
                n += 1
    return n


def load_daily_files():
    """把 data/daily/*.json 直接作为事实来源。

    这是给「自己采集 / 手工整理」的用户准备的路：不用凑齐那批私有原始文件，
    只要按格式往 dashboard/data/daily/ 里放 JSON，就能组装出看板。
    """
    out = []
    if not os.path.isdir(DAILY):
        return out
    for fn in sorted(os.listdir(DAILY)):
        if not fn.endswith('.json'):
            continue
        fp = os.path.join(DAILY, fn)
        try:
            with open(fp, encoding='utf-8') as f:
                d = json.load(f)
        except Exception as e:
            print('跳过无法解析的 %s：%s' % (fn, str(e)[:60]))
            continue
        if not isinstance(d, dict) or not d.get('date') or d.get('accounts') is None:
            print('跳过结构不对的 %s（需要 date 与 accounts 两个字段）' % fn)
            continue
        out.append(d)
    return out


def main():
    os.makedirs(DAILY, exist_ok=True)
    builders = [build_mp_ahp(), build_mp_jxy(), build_douyin(), build_zhihu(),
                build_xhs_yangyang(), build_xhs_susu(), build_xhs_paipai(), build_channels()]
    ESTIMATED = set()

    # 累积历史：读已有 index.json 打底，本次抓取覆盖同日（否则每次只剩最近 7 天）
    days = {}

    # 0) 先把 data/daily/*.json 当作事实来源铺底（支持用户自带数据）
    _pre = load_daily_files()
    for _d in _pre:
        days[_d['date']] = _d
    if _pre:
        print('已读入 %d 个 daily 快照作为底稿' % len(_pre))

    old_path = os.path.join(DATA, 'index.json')
    if os.path.exists(old_path):
        try:
            _old = json.load(open(old_path, encoding='utf-8'))
            for _x in _old.get('days', []):
                days[_x['date']] = _x
        except Exception:
            pass

    def slot(day):
        if day not in days:
            days[day] = {'date': day, 'accounts': [], 'meta': {'sources': {}, 'warnings': []}}
        return days[day]

    def ensure_acc(d, acc_id, pf, name):
        rows = [a for a in d['accounts'] if a['accountId'] == acc_id]
        if rows:
            rows[0]['platform'] = pf
            rows[0]['accountName'] = name
            return rows[0]
        row = {
            'accountId': acc_id, 'platform': pf, 'accountName': name,
            'fansTotal': None, 'fansNet': None, 'fansEstimated': False,
            'postCount': 0, 'privateDomain': None, 'contents': []
        }
        d['accounts'].append(row)
        return row

    for acc_id, name, pf, by, total, net, net_day in builders:
        # 内容按日（同账号同日覆盖，不重复追加）
        for day, cs in by.items():
            row = ensure_acc(slot(day), acc_id, pf, name)
            # ★2026-11-20 用户要求「不要丢数据」：新快照只覆盖同名内容，
            #   快照里已消失（笔记被删/被限流滚出列表/接口缺行）的旧内容一律保留，
            #   否则一次采集抖动就会把历史条目连同互动数一起抹掉。
            old = row.get('contents') or []
            if old:
                seen = set((c.get('title') or '').strip() for c in cs)
                kept = [c for c in old if (c.get('title') or '').strip() not in seen]
                if kept:
                    print('  保留旧内容 %s %s：%d 条（新快照缺失）' % (day, acc_id, len(kept)))
                    cs = list(cs) + kept
            row['postCount'] = len(cs)
            row['contents'] = sorted(cs, key=lambda x: x['publishTime'], reverse=True)
        # 粉丝总量
        if total is not None and net_day:
            ensure_acc(slot(net_day), acc_id, pf, name)['fansTotal'] = total
        # 每日净增
        if isinstance(net, dict):
            for day, v in net.items():
                if day < FLOOR:
                    continue
                ensure_acc(slot(day), acc_id, pf, name)['fansNet'] = v
        elif net is not None and net_day:
            ensure_acc(slot(net_day), acc_id, pf, name)['fansNet'] = net

    # 公众号逐日粉丝（用户分析页：新增/取消/净增/累计关注）
    for fn, acc_id, acc_name in [('_mp_users_ahp.json', 'mp_ahp', '智研圆桌'),
                                 ('_mp_users_jxy.json', 'mp_jxy', '教研前线')]:
        uf = read_json(fn) or {}
        for r in uf.get('rows') or []:
            day = r.get('date')
            if not day or day < FLOOR:
                continue
            row = ensure_acc(slot(day), acc_id, 'wechat_mp', acc_name)
            if r.get('total') is not None:
                row['fansTotal'] = r['total']
            if r.get('net') is not None:
                row['fansNet'] = r['net']

    # 小红书粉丝逐日（粉丝数据页接口，精确值）
    XHS_API_DAYS = {}     # 本次 fans 接口真正出了数的日期，涨粉页只补这些之外的日子
    for fn, acc_id, acc_name in [('_xhs_fans_pp.txt', 'xhs_paipai', '学术志考博-阿柚学长'),
                                 ('_xhs_fans_susu.txt', 'xhs_susu', '柠檬'),
                                 ('_xhs_fans_yy.txt', 'xhs_yangyang', '小鹿来了')]:
        XHS_API_DAYS.setdefault(acc_id, set())
        fans, net, total = load_xhs_fans(fn)
        for day, v in fans.items():
            if day < FLOOR or v is None:
                continue
            ensure_acc(slot(day), acc_id, 'xiaohongshu', acc_name)['fansTotal'] = v
        for day, v in net.items():
            if day < FLOOR:
                continue
            ensure_acc(slot(day), acc_id, 'xiaohongshu', acc_name)['fansNet'] = v
            XHS_API_DAYS[acc_id].add(day)
        if total is not None:
            ensure_acc(slot(TODAY.isoformat()), acc_id, 'xiaohongshu', acc_name)['fansTotal'] = total

    # 小红书「涨粉数据」页（账号概览 → 涨粉数据 → 近7日 → 导出）
    # 官方权威口径：净涨粉 / 新增关注 / 取消关注，比 fans 接口早一天出数（fans 接口 T 日只到 T-2）。
    # 用法：只补 fans 接口「还没出数」的那一天——净增取官方净涨粉，
    #       总量用「前一日已知总量 + 净增」推出来，保证 总量变化 == 净增 能勾稽。
    # 已有值（fans 接口出的）一律不覆盖，避免两套口径在同一天打架。
    for fn, acc_id, acc_name in [('_xhs_grow_yy.json', 'xhs_yangyang', '小鹿来了'),
                                 ('_xhs_grow_susu.json', 'xhs_susu', '柠檬'),
                                 ('_xhs_grow_pp.json', 'xhs_paipai', '学术志考博-阿柚学长')]:
        g = read_json(fn) or {}
        grows = [r for r in (g.get('rows') or []) if r.get('date') and r.get('date') >= FLOOR
                 and r.get('net') is not None]
        if not grows:
            continue
        # 已知总量（fans 接口给的）按日期排序，用于推缺日
        known = sorted((d['date'], a['fansTotal']) for d in days.values() for a in d['accounts']
                       if a['accountId'] == acc_id and a.get('fansTotal') is not None
                       and not a.get('fansFromGrow'))
        for r in grows:
            day, net = r['date'], int(r['net'])
            if day in XHS_API_DAYS.get(acc_id, set()):
                continue                      # fans 接口本次已出数，以它为准
            row = ensure_acc(slot(day), acc_id, 'xiaohongshu', acc_name)
            row['fansNet'] = net
            row['fansFromGrow'] = True
            # 总量一律用「前一日已知总量 + 净增」重算，避免沿用上一轮推出来的旧值
            prev = [t for (d0, t) in known if d0 < day]
            if prev:
                row['fansTotal'] = prev[-1] + net
                row['fansTotalFromGrow'] = True

    # 视频号关注者（增长详情：每日净增 + 关注者总数）
    cf = read_json('_ch_fans.json') or {}
    for item in cf.get('rows') or []:
        day = item.get('date')
        if not day or day < FLOOR:
            continue
        row = ensure_acc(slot(day), 'ch_susu', 'channels', '柠檬科研笔记')
        if item.get('total') is not None:
            row['fansTotal'] = item['total']
        if item.get('net') is not None:
            row['fansNet'] = item['net']

    # 知乎关注者逐日（关注者分析 → 数据列表）
    zf = read_json('_zh_fans.json') or {}
    for r in zf.get('rows') or []:
        day = r.get('date')
        if not day or day < FLOOR:
            continue
        row = ensure_acc(slot(day), 'zh_mingren', 'zhihu', '老学长')
        if r.get('total') is not None:
            row['fansTotal'] = r['total']
        if r.get('net') is not None:
            row['fansNet'] = r['net']

    # 抖音只给「当前总量」，没有逐日总量：用「后一日总量 − 该日净增」整条倒推
    # （末日的净增尚未结算，按 0 处理），保证总量变化 ≈ 净增可勾稽
    _dy_rows = []
    for _day in sorted(days):
        for _a in days[_day]['accounts']:
            if _a['accountId'] == 'dy_aidou':
                _dy_rows.append((_day, _a))
    _dy_rows.sort(key=lambda x: x[0])
    # 从「最后一个已知总量」（通常=今天）往回逐日推，缺总量的日子也要参与，
    # 否则中间某天没总量时会整段断链（2026-11-16 踩过：13 号被算成 90，14/15 号留空）。
    _last_known = None
    for _i, (_d0, _a0) in enumerate(_dy_rows):
        if _a0.get('fansTotal') is not None:
            _last_known = _i
    if _last_known:
        # 抖音后台只给「当前总量」，历史天的总量一律以倒推为准，
        # 先清掉上一轮可能推歪的旧值，避免脏值被 continue 跳过。
        for _k in range(0, _last_known):
            _dy_rows[_k][1]['fansTotal'] = None
        for _k in range(_last_known - 1, -1, -1):
            _cur = _dy_rows[_k][1]
            _nxt = _dy_rows[_k + 1][1]
            if _cur.get('fansTotal') is not None or _nxt.get('fansTotal') is None:
                continue
            _n = _nxt.get('fansNet') or 0
            _cur['fansTotal'] = _nxt['fansTotal'] - _n

    # 估算标记：后台只给到「2.1万」这类概数
    for d in days.values():
        for a in d['accounts']:
            if a['accountId'] in ESTIMATED:
                a['fansEstimated'] = True

    # 私域量（小裂变 SCRM，按平台）
    scrm = load_scrm()
    for day, v in scrm.items():
        d = slot(day)
        d['privateDomainTotal'] = v.get('total')
        d['privateDomainByPlatform'] = v.get('byPlatform') or {}

    # T-1 口径：当天的净增 / 单篇涨粉一律置空（各平台当天数据都还没结算）
    _today_s = TODAY.isoformat()
    for _d in days.values():
        if _d['date'] >= _today_s:
            for _a in _d['accounts']:
                _a['fansNet'] = None
                for _c in _a['contents']:
                    _c['follows'] = None

    # ★当天整日不入库（用户 2026-11-16 明确要求）：
    # 看板只统计到 T-1，当天数据一律丢弃——既不显示半天数据，也不留「非终值」行。
    # 注意必须放在抖音「当前总量倒推」之后，那段要用今天这条总量往回推。
    # --until YYYY-MM-DD：手工补采时把上界压到指定日期（含），只保留到那天，
    #   例：只统计 11-13/11-14 时用 `build_data.py --until 2026-11-14`，
    #   之后的日期（含昨天的）等日常定时任务再补。
    _until = None
    for _i, _arg in enumerate(sys.argv):
        if _arg == '--until' and _i + 1 < len(sys.argv):
            _until = sys.argv[_i + 1]
    _dropped = [k for k in days if k >= _today_s or (_until and k > _until)]
    for _k in _dropped:
        days.pop(_k)
    if _dropped:
        print('已剔除超出范围的数据：%s（%s）' % (
            ', '.join(sorted(_dropped)),
            ('只保留到 %s' % _until) if _until else '只统计到 T-1'))

    # ★小红书缺链清单：链接只用主页页态法（技能 xhs-note-links）采的真链，
    #   取不到就留纯文本。这里报出来，方便下一轮定向补采。
    if MISSING_XHS_LINKS:
        print('小红书缺真链 %d 条（标题保留纯文本，下次用主页页态法补采）：' % len(MISSING_XHS_LINKS))
        for _n, _t in MISSING_XHS_LINKS:
            print('   - [%s] %s' % (_n, _t[:46]))

    # 补齐状态（按天判断，不要用全局累积）
    for d in days.values():
        day_acc = set(a['accountId'] for a in d['accounts'])
        # 采集是否成功：没有失败证据就是成功；「当天没发内容」不等于采集失败
        d['meta']['sources'] = {
            'wechat_mp': 'ok', 'xiaohongshu': 'ok', 'douyin': 'ok',
            'zhihu': 'ok', 'channels': 'ok'
        }
        d['meta']['sources']['private_domain'] = 'ok' if d.get('privateDomainByPlatform') else 'missing'
        # T-1 口径：只有早于今天的数据算完整自然日
        d['meta']['isFinal'] = d['date'] < TODAY.isoformat()
        d['meta']['accountStatus'] = {
            a: ('ok' if a in day_acc else 'no-data')
            for a in ['mp_ahp', 'mp_jxy', 'xhs_yangyang', 'xhs_paipai', 'xhs_susu',
                      'dy_aidou', 'zh_mingren', 'ch_susu']
        }
        # 当天没有任何内容的平台（只作参考，不算缺失）
        pf_have = set(a['platform'] for a in d['accounts'] if a.get('postCount'))
        d['meta']['noContent'] = [PF_CN[k] for k in PLATFORMS if k not in pf_have]
        d['meta']['warnings'] = []

    for d in days.values():
        d['accounts'].sort(key=lambda x: (x['platform'], x['accountId']))
        for a in d['accounts']:
            a.pop('fansFromGrow', None)
            a.pop('fansTotalFromGrow', None)

    drop_dead_contents(days)
    _n = merge_comp(days)
    if _n:
        print('comp merged: %d contents' % _n)

    out_days = [days[k] for k in sorted(days.keys())]
    idx = {'updatedAt': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'days': out_days}
    with open(os.path.join(DATA, 'index.json'), 'w', encoding='utf-8') as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)
    for d in out_days:
        with open(os.path.join(DAILY, d['date'] + '.json'), 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)

    print('days=%d' % len(out_days))
    for d in out_days:
        tot = sum(a['postCount'] for a in d['accounts'])
        print(' %s 账号%2d 内容%3d' % (d['date'], len(d['accounts']), tot))

    # 新增内容自动打主题标签（失败不影响数据，下次会补）
    if '--no-topics' not in sys.argv:
        auto_topics(idx)

    # 公众号「发表时间」只有日期时，去文章页补真实时分（2026-11-21 加进主流程，
    # 否则每次 build 都会把 fix_mp_ptime 补过的时分冲回 00:00）
    auto_pptime()

    # 同步刷新离线单文件版（双击就能看，不依赖本地服务）
    if '--no-offline' not in sys.argv:
        auto_offline()


def auto_pptime():
    """build 收尾的两个回填（独立子进程，避免污染本进程的 sys.argv）：
    1) fix_ch_links.py  —— 视频号 pins 表里的短链 + 精确时分（build 会把时分冲回 00:00）
    2) fix_mp_ptime.py  —— 公众号只有日期时去文章页补真实时分
    两者都幂等、只填空缺，必须跑在 auto_offline() 之前。"""
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _here = os.path.dirname(os.path.abspath(__file__))
    for script in ('fix_ch_links.py', 'fix_mp_ptime.py'):
        if not os.path.isfile(os.path.join(_here, script)):
            print('跳过 %s（未随包提供，不影响本次汇总）' % script)
            continue
        try:
            subprocess.run([sys.executable, os.path.join(root, 'scripts', script)],
                           cwd=root, timeout=420)
        except Exception as e:
            print('  %s 跳过：%s' % (script, str(e)[:80]))


def auto_offline():
    """重新生成 dashboard-offline.html（单文件，数据内嵌）"""
    try:
        import importlib.util
        _bp = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'build_offline.py')
        if not os.path.isfile(_bp):
            print('离线版：未随包提供 build_offline.py，跳过（不影响在线版）')
            return
        spec = importlib.util.spec_from_file_location('build_offline', _bp)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.main()
    except Exception as e:
        print('离线版：生成失败（%s），不影响在线版' % str(e)[:60])


def auto_topics(idx):
    """有新增内容时自动补主题标签；网关不可用就跳过，不阻断组装"""
    try:
        topics_path = os.path.join(DATA, 'topics.json')
        old = set()
        if os.path.exists(topics_path):
            try:
                prev = json.load(open(topics_path, encoding='utf-8'))
                old = set(x['key'] for x in prev.get('items', []))
            except Exception:
                old = set()

        keys = set()
        for d in idx.get('days', []):
            for a in d.get('accounts', []):
                for c in a.get('contents', []):
                    t = (c.get('title') or '').strip()
                    if t:
                        keys.add(a['accountId'] + '|' + d['date'] + '|' + t[:30])
        todo = keys - old
        if not todo:
            print('主题标签：无新增（%d 条已覆盖）' % len(keys))
            return

        # 打标脚本是可选项：开源包里没带就安静跳过，别让人以为装坏了
        _bt = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'build_topics.py')
        if not os.path.isfile(_bt):
            print('主题标签：未启用（没有 build_topics.py），本次跳过，不影响数据')
            return

        print('主题标签：发现 %d 条新内容，开始打标…' % len(todo))

        # 网关是否可达（不可达就别卡住组装）
        try:
            req = urllib.request.Request('http://127.0.0.1:8788/v1/models',
                                         headers={'Authorization': 'Bearer wb-local'})
            urllib.request.urlopen(req, timeout=4).read(1)
        except Exception as e:
            print('主题标签：AI 网关不可用（%s），本次跳过，下次采集自动补' % str(e)[:50])
            return

        import importlib.util
        spec = importlib.util.spec_from_file_location('build_topics', _bt)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.main()
    except Exception as e:
        print('主题标签：失败（%s），不影响数据，下次会重试' % str(e)[:80])


if __name__ == '__main__':
    main()
