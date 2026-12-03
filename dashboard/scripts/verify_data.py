#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""看板数据核对脚本
每次 build_data 之后必须跑，用于发现日期错位、勾稽不平、数值突变等问题。

用法：python scripts/verify_data.py
退出码：0 通过 / 1 有错误 / 2 只有警告
"""
import json, re
import os
import sys
import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(os.path.dirname(BASE), 'data', 'index.json')

errors = []
warns = []
oks = []


def err(msg):
    errors.append(msg)


def warn(msg):
    warns.append(msg)


def ok(msg):
    oks.append(msg)


def main():
    if not os.path.exists(DATA):
        print('找不到 data/index.json')
        return 1
    idx = json.load(open(DATA, encoding='utf-8'))
    days = sorted(idx.get('days', []), key=lambda d: d['date'])
    if not days:
        print('没有数据')
        return 1

    dates = [d['date'] for d in days]

    # 1. 日期连续性
    gaps = []
    for i in range(1, len(dates)):
        a = datetime.date.fromisoformat(dates[i - 1])
        b = datetime.date.fromisoformat(dates[i])
        if (b - a).days != 1:
            gaps.append(dates[i - 1] + ' → ' + dates[i])
    if gaps:
        err('日期断档：' + '；'.join(gaps))
    else:
        ok('日期连续：%s ~ %s（%d 天）' % (dates[0], dates[-1], len(dates)))

    # 1.5 当天数据禁止入库（用户 2026-11-16 要求：只统计到 T-1）
    today_s = datetime.date.today().isoformat()
    future = [d for d in dates if d >= today_s]
    if future:
        err('出现当天/未来日期的数据：%s（看板只允许统计到 T-1，重跑 build_data.py 会整日剔除）'
            % ', '.join(future))
    else:
        ok('无当天数据：最新到 %s（T-1 口径）' % dates[-1])

    # 2. 每个账号的粉丝总量跨日勾稽：total[d] - total[d-1] 应约等于 net[d]
    by_acc = {}
    for d in days:
        for a in d.get('accounts', []):
            by_acc.setdefault(a['accountId'], []).append((d['date'], a))

    for acc_id, seq in by_acc.items():
        pts = [(dt, a) for dt, a in seq if a.get('fansTotal') is not None]
        if len(pts) < 2:
            continue
        for i in range(1, len(pts)):
            d0, a0 = pts[i - 1]
            d1, a1 = pts[i]
            diff = a1['fansTotal'] - a0['fansTotal']
            net = a1.get('fansNet')
            # 总量缺失（当天还没出数）时不参与勾稽，只可能是净增有值总量没有
            if net is None or a1.get('fansTotal') is None:
                continue
            # 容差 3：小红书的口径里「新增-取关」与「总量变化」本身就有几人的小差
            if abs(diff - net) > 3:
                err('%s %s：总量变化 %+d，但净增记的是 %+d（差 %+d）'
                    % (acc_id, d1, diff, net, diff - net))
        ok('%s：粉丝总量与净增勾稽通过（%d 个点）' % (acc_id, len(pts)))

    # 3. 净增突变检测（对比该账号区间均值）
    for acc_id, seq in by_acc.items():
        nets = [(dt, a['fansNet']) for dt, a in seq if a.get('fansNet') is not None]
        if len(nets) < 3:
            continue
        vals = [abs(v) for _, v in nets]
        avg = sum(vals) / len(vals)
        for dt, v in nets:
            if avg > 0 and abs(v) > avg * 6 and abs(v) > 50:
                warn('%s %s：净增 %+d，是该账号均值（%.0f）的 %.1f 倍，确认一下是不是真实波动'
                     % (acc_id, dt, v, avg, abs(v) / avg))

    # 4. 内容条数与 postCount 一致、内容日期不越界、无重复
    for d in days:
        dt = d['date']
        for a in d.get('accounts', []):
            cs = a.get('contents') or []
            if a.get('postCount') != len(cs):
                err('%s %s：postCount=%s 但内容 %d 条' % (dt, a['accountId'], a.get('postCount'), len(cs)))
            ids = [c.get('id') for c in cs]
            if len(ids) != len(set(ids)):
                err('%s %s：内容 ID 重复' % (dt, a['accountId']))
            for c in cs:
                if (c.get('publishTime') or '')[:10] != dt:
                    err('%s %s：内容《%s》发布时间 %s 不在当天'
                        % (dt, a['accountId'], (c.get('title') or '')[:16], c.get('publishTime')))
    ok('内容条数 / 日期归属 / 重复 ID：检查完成')

    # 5. 私域：合计 == 分平台之和
    for d in days:
        pbp = d.get('privateDomainByPlatform') or {}
        tot = d.get('privateDomainTotal')
        if tot is not None and sum(pbp.values()) != tot:
            err('%s：私域合计 %s ≠ 分平台之和 %s' % (d['date'], tot, sum(pbp.values())))
    ok('私域合计与分平台之和：检查完成')

    # 6. 粉丝总量突变（同一账号单日变化超过 5% 且绝对值大于 100）
    for acc_id, seq in by_acc.items():
        pts = [(dt, a['fansTotal']) for dt, a in seq if a.get('fansTotal') is not None]
        for i in range(1, len(pts)):
            d0, v0 = pts[i - 1]
            d1, v1 = pts[i]
            if v0 and abs(v1 - v0) > max(100, v0 * 0.05):
                warn('%s %s：粉丝总量从 %s 跳到 %s（%+.1f%%），异常波动请核对源数据'
                     % (acc_id, d1, format(v0, ','), format(v1, ','), (v1 - v0) / v0 * 100))

    # 7. 比率口径体检：互动数不可能大于曝光（2026-11-16 知乎把「赞同数」当阅读量，互动率算出 1266%）
    bad = []
    for d in days:
        for a in d.get('accounts', []):
            for c in a.get('contents') or []:
                v = c.get('views')
                parts = [c.get('likes'), c.get('comments'), c.get('collects')]
                if v is None or v == 0:
                    if any((p or 0) > 0 for p in parts):
                        bad.append('%s %s《%s》曝光为 0 却有互动'
                                   % (d['date'], a['accountId'], (c.get('title') or '')[:14]))
                    continue
                inter = sum(p or 0 for p in parts)
                if inter > v:
                    bad.append('%s %s《%s》互动 %d > 曝光 %s（互动率 %.0f%%）'
                               % (d['date'], a['accountId'], (c.get('title') or '')[:14],
                                  inter, format(v, ','), inter / v * 100))
    if bad:
        for b in bad[:8]:
            err('比率口径异常：' + b)
        if len(bad) > 8:
            err('比率口径异常另有 %d 条，请查 fans/views 字段映射' % (len(bad) - 8))
    else:
        ok('比率口径体检：互动数均不超过曝光，无 >100% 互动率')

    # 8. 发布时间占位体检（2026-11-21）：后台列表只给日期，兜底成 00:00 会看起来"时间不对"
    tot_c = 0
    place = []
    for d in days:
        for a in d.get('accounts', []):
            for c in a.get('contents') or []:
                pt = str(c.get('publishTime') or '')
                if not pt:
                    continue
                tot_c += 1
                # ★2026-11-21 修：原来只认 ' 00:00'，把「只有日期没有时分」（2026-11-01）的 88 条全漏了，
                #   导致 verify 报「全部有真实时分」而用户看到的是没有时间的。两种都算占位。
                if (':' not in pt) or pt.endswith(' 00:00'):
                    place.append('%s %s《%s》%s' % (d['date'], a['accountId'],
                                                   (c.get('title') or '')[:12], pt))
    if tot_c and place:
        ratio = len(place) / float(tot_c)
        msg = ('发布时间占位 %.0f%%（%d/%d 条没有时分：只有日期或被兜底成 00:00）'
               % (ratio * 100, len(place), tot_c))
        if ratio > 0.3:
            err(msg + '｜示例：' + '；'.join(place[:2]))
        else:
            warn(msg)
    elif tot_c:
        ok('发布时间：%d 条全部有真实时分（没有只有日期/00:00 的）' % tot_c)

    # 9. 数据新鲜度（2026-11-21）：看板最新一天落后今天超过 2 天就该提醒补采
    latest = days[-1]['date'] if days else ''
    if latest:
        try:
            gap = (datetime.date.today() - datetime.date(*[int(x) for x in latest.split('-')])).days
            if gap > 2:
                warn('数据停在 %s（落后 %d 天），先补采再发看板' % (latest, gap))
            else:
                ok('数据新鲜度：最新 %s（落后 %d 天）' % (latest, gap))
        except Exception:
            pass

    # 10. 页面是否在读内嵌快照（2026-11-21 真凶：fetch data/ 404 后静默回退到 __DASH_EMBED）
    wk = os.path.join(os.path.dirname(os.path.dirname(BASE)), '新媒体创作工作台')
    srv = os.path.join(wk, 'server.py')
    idx = os.path.join(wk, 'index.html')
    has_route = False
    if os.path.isfile(srv):
        try:
            txt = open(srv, encoding='utf-8', errors='ignore').read()
            has_route = '/data/' in txt
            dbg = 'len=%d has=%s' % (len(txt), has_route)
        except Exception as e:
            dbg = 'read error: %s' % str(e)[:60]
            warn('读 server.py 失败：' + dbg)
        else:
            if not has_route:
                warn('server.py 已找到但没匹配到 /data/ 路由（%s）' % dbg)
    if not os.path.isfile(srv):
        warn('没找到工作台 server.py（%s），跳过页面取数检查' % srv)
    elif not has_route:
        err('工作台 server.py 缺 /data/ 路由：页面会 404 后静默回退到内嵌快照，看板永远是旧的')
    else:
        ok('工作台已挂 /data/ 路由，看板读实时数据')
    if os.path.isfile(idx):
        try:
            h = open(idx, encoding='utf-8', errors='ignore').read()
            m = re.search(r'__DASH_EMBED = \{"index":\{"updatedAt":"([^"]+)"', h)
            if m:
                emb = m.group(1)[:10]
                if latest and emb < latest:
                    warn('index.html 内嵌快照停在 %s，比实时数据 %s 旧（仅兜底用，别让它生效）' % (emb, latest))
                else:
                    ok('内嵌快照 %s 不比实时数据旧' % emb)
        except Exception:
            pass

    # 11. 内容字段完整率（2026-11-21）：点赞/收藏/曝光空缺说明详情没采到，别等用户发现
    pf_stat = {}
    for d in days:
        for a in d.get('accounts') or []:
            st = pf_stat.setdefault(a.get('platform'), {'n': 0, 'nv': 0, 'nl': 0, 'nc': 0})
            for c in a.get('contents') or []:
                st['n'] += 1
                if c.get('views') is None:
                    st['nv'] += 1
                if c.get('likes') is None:
                    st['nl'] += 1
                if c.get('collects') is None:
                    st['nc'] += 1
    NAME = {'wechat_mp': '公众号', 'xiaohongshu': '小红书', 'douyin': '抖音',
            'zhihu': '知乎', 'channels': '视频号'}
    pf_bad = 0
    for pf, st in sorted(pf_stat.items()):
        if not st['n']:
            continue
        nm = NAME.get(pf, pf)
        if st['nv']:
            pf_bad += 1
            warn('%s：%d/%d 条没有曝光数（views 为空）' % (nm, st['nv'], st['n']))
        if st['nl'] and st['nl'] * 10 > st['n']:
            pf_bad += 1
            err('%s：%d/%d 条缺点赞（超 10%%），详情没采到，先补采再发' % (nm, st['nl'], st['n']))
        elif st['nl']:
            pf_bad += 1
            warn('%s：%d/%d 条缺点赞/收藏，建议补采' % (nm, st['nl'], st['n']))
    if not pf_bad:
        ok('内容字段完整：%d 条内容，各平台曝光/点赞/收藏均无空缺' % sum(v['n'] for v in pf_stat.values()))

    # 12. 每日平台覆盖度（2026-11-21）：某天只有 1~2 个平台有内容，先怀疑漏采（周末也可能正常）
    thin = []
    for d in days:
        pfs = set(a.get('platform') for a in d.get('accounts') or [] if a.get('postCount'))
        if len(pfs) <= 2:
            thin.append('%s(%d 个平台)' % (d['date'], len(pfs)))
    if thin:
        warn('这些日期只有 1~2 个平台有内容，确认是没发还是漏采：' + '、'.join(thin[-6:]))
    else:
        ok('每日平台覆盖度：每天都有 3 个以上平台有内容')

    # 输出
    print('=' * 56)
    for m in oks:
        print('  OK   ' + m)
    for m in warns:
        print('  WARN ' + m)
    for m in errors:
        print('  FAIL ' + m)
    print('=' * 56)
    print('错误 %d 项，警告 %d 项' % (len(errors), len(warns)))

    if errors:
        return 1
    if warns:
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
