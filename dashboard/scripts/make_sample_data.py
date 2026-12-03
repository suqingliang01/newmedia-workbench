# -*- coding: utf-8 -*-
"""生成示例数据，让数据看板立刻有东西可看。

用法：
    python dashboard/scripts/make_sample_data.py            # 生成近 7 天
    python dashboard/scripts/make_sample_data.py --days 30  # 生成近 30 天
    python dashboard/scripts/make_sample_data.py --clean    # 先清空再生成

生成位置：dashboard/data/daily/YYYY-MM-DD.json
生成后跑一次：python dashboard/scripts/build_data.py

注意：这只是示例。看完效果后，把 daily/ 里的文件删掉，换成你自己采集的真实数据。
"""
import argparse
import io
import json
import os
import random
from datetime import date, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
DASH = os.path.dirname(BASE)
DAILY = os.path.join(DASH, 'data', 'daily')

# 账号示例：id, 平台, 名字, 起始粉丝
ACCOUNTS = [
    ('mp_demo1', 'wechat_mp', '教研前线', 86000),
    ('mp_demo2', 'wechat_mp', '智研圆桌', 35000),
    ('xhs_demo1', 'xiaohongshu', '小鹿', 12000),
    ('xhs_demo2', 'xiaohongshu', '阿柚', 8000),
    ('xhs_demo3', 'xiaohongshu', '柠檬', 9000),
    ('dy_demo1', 'douyin', '豆豆', 280),
    ('zh_demo1', 'zhihu', '老学长', 700),
    ('ch_demo1', 'channels', '柠檬科研笔记', 56000),
]

TITLES = [
    '一篇讲清选题从哪来',
    '这个工具我用了一个月',
    '三条经验，少走两年弯路',
    '数据不好看的时候先查这三项',
    '同一天两个账号别加在一起',
    '排版这件事，一次做对就够',
    '为什么我不再手写索引',
    '把重复动作交给脚本之后',
]

PLATFORM_LABEL = {
    'wechat_mp': '公众号',
    'channels': '视频号',
    'xiaohongshu': '小红书',
    'douyin': '抖音',
    'zhihu': '知乎',
}


def make_day(d, fans, seed):
    """造一天的数据。fans 是 {accountId: 当前粉丝}，会就地累加。"""
    rnd = random.Random(seed)
    accounts = []
    for aid, pf, name, _ in ACCOUNTS:
        base = fans[aid]
        net = rnd.randint(-3, 40) if pf in ('wechat_mp', 'xiaohongshu') else rnd.randint(0, 6)
        base += net
        fans[aid] = base
        cnt = rnd.randint(0, 3) if pf in ('wechat_mp', 'xiaohongshu', 'zhihu') else 0
        contents = []
        for _ in range(cnt):
            views = rnd.randint(80, 4000)
            likes = int(views * rnd.uniform(0.01, 0.08))
            contents.append({
                'id': str(rnd.randint(10**18, 10**19 - 1)),
                'title': rnd.choice(TITLES),
                'publishTime': '%s %02d:%02d' % (d.isoformat(), rnd.randint(8, 21), rnd.randint(0, 59)),
                'type': 'article' if pf == 'wechat_mp' else ('answer' if pf == 'zhihu' else 'note'),
                'views': views,
                'likes': likes,
                'comments': int(likes * rnd.uniform(0.05, 0.3)),
                'collects': int(likes * rnd.uniform(0.3, 1.2)),
                'shares': int(likes * rnd.uniform(0.2, 0.8)),
                'follows': int(likes * rnd.uniform(0.05, 0.4)),
                'url': 'https://example.com/demo/%s' % rnd.randint(100000, 999999),
            })
        accounts.append({
            'accountId': aid,
            'platform': pf,
            'accountName': name,
            'fansTotal': base,
            'fansNet': net,
            'fansEstimated': False,
            'postCount': cnt,
            'privateDomain': None,
            'contents': contents,
        })
    by_pf = {}
    for a in accounts:
        if a['privateDomain']:
            by_pf[a['platform']] = by_pf.get(a['platform'], 0) + a['privateDomain']
    return {
        'date': d.isoformat(),
        'accounts': accounts,
        'meta': {
            'sources': {p: 'demo' for p in PLATFORM_LABEL},
            'warnings': ['这是示例数据，不是真实采集结果'],
            'isFinal': True,
            'sample': True,
            'accountStatus': {a['accountId']: 'demo' for a in accounts},
            'noContent': ['抖音', '视频号'],
        },
        'privateDomainTotal': sum(by_pf.values()),
        'privateDomainByPlatform': by_pf,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--days', type=int, default=7)
    ap.add_argument('--clean', action='store_true', help='先删掉已有快照')
    args = ap.parse_args()

    os.makedirs(DAILY, exist_ok=True)
    if args.clean:
        n = 0
        for f in os.listdir(DAILY):
            if f.endswith('.json'):
                os.remove(os.path.join(DAILY, f))
                n += 1
        print('已清空 %d 个旧快照' % n)

    fans = {a[0]: a[3] for a in ACCOUNTS}
    end = date.today() - timedelta(days=1)          # 默认到 T-1
    start = end - timedelta(days=args.days - 1)

    d = start
    made = 0
    while d <= end:
        row = make_day(d, fans, seed=int(d.strftime('%Y%m%d')))
        fp = os.path.join(DAILY, d.isoformat() + '.json')
        io.open(fp, 'w', encoding='utf-8').write(
            json.dumps(row, ensure_ascii=False, indent=1))
        made += 1
        d += timedelta(days=1)

    print('')
    print('已生成 %d 天示例快照：%s ~ %s' % (made, start.isoformat(), end.isoformat()))
    print('位置：%s' % DAILY)
    print('')
    print('下一步：python dashboard/scripts/build_data.py')
    print('然后打开 http://127.0.0.1:8765/ → 数据看板')
    print('')
    print('看完记得删掉示例：python dashboard/scripts/make_sample_data.py --clean')
    print('')


if __name__ == '__main__':
    main()
