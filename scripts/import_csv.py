# -*- coding: utf-8 -*-
"""把平台导出的 CSV 转成看板要的 daily JSON。

适用场景：公众号/小红书/抖音后台都能导出 Excel 或 CSV，但列名和格式各不相同。
这个脚本按「固定列名」读，你只要把导出文件的表头改成下面这些名字（或者在 Excel 里
把列挪到对应位置），就能直接生成看板数据。

用法：
    python scripts/import_csv.py --csv 我的导出.csv --date 2026-12-03 \
        --account-id mp_main --platform wechat_mp --account-name 我的公众号 \
        --fans 86420 --fans-net 135

    # 只看会生成什么，不写文件
    python scripts/import_csv.py --csv x.csv --date 2026-12-03 --platform xhs \
        --account-id xhs_main --account-name 我的小红书 --fans 12860 --dry-run

支持的列名（表头，大小写不敏感，缺的列留空即可）：
    title            标题（必填）
    views            阅读 / 播放量
    likes            点赞
    comments         评论
    collects         收藏
    shares           分享
    follows          这篇带来的涨粉
    publishTime      发布时间，形如 2026-12-03 09:15
    url              原文链接
    id               作品 ID（不填会用标题+时间生成）

输出：
    dashboard/data/daily/<date>.json
    同一天已有文件时会合并：同 accountId 的旧记录被替换，其他账号保留。
"""
import argparse
import csv
import datetime
import io
import json
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAILY = os.path.join(BASE, 'dashboard', 'data', 'daily')

PLATFORMS = {
    'wechat_mp': '公众号',
    'channels': '视频号',
    'xiaohongshu': '小红书',
    'douyin': '抖音',
    'zhihu': '知乎',
}
# 常见别名 → 标准列名
ALIAS = {
    '标题': 'title', '题目': 'title', '内容标题': 'title', '视频标题': 'title',
    '阅读': 'views', '阅读数': 'views', '阅读量': 'views', '播放': 'views',
    '播放数': 'views', '播放量': 'views', '曝光': 'views',
    '点赞': 'likes', '点赞数': 'likes', '赞': 'likes',
    '评论': 'comments', '评论数': 'comments',
    '收藏': 'collects', '收藏数': 'collects',
    '分享': 'shares', '分享数': 'shares', '转发': 'shares', '转发数': 'shares',
    '涨粉': 'follows', '涨粉数': 'follows', '新增粉丝': 'follows',
    '发布时间': 'publishTime', '时间': 'publishTime', '发布日期': 'publishTime',
    '链接': 'url', '原文链接': 'url', '作品链接': 'url',
    'id': 'id', '作品id': 'id', '笔记id': 'id',
}


def norm_key(k):
    k = (k or '').strip().replace('\ufeff', '')
    low = k.lower()
    if low in ('title', 'views', 'likes', 'comments', 'collects', 'shares',
               'follows', 'publishtime', 'url', 'id'):
        return 'publishTime' if low == 'publishtime' else low
    return ALIAS.get(k, ALIAS.get(k.replace(' ', ''), ''))


def read_rows(path):
    """读 CSV，自动在 UTF-8 和 GBK 之间试编码（Excel 导出常是 GBK）。"""
    for enc in ('utf-8-sig', 'utf-8', 'gbk', 'gb18030'):
        try:
            with io.open(path, encoding=enc, newline='') as f:
                rows = list(csv.reader(f))
            if rows:
                return rows, enc
        except (UnicodeDecodeError, LookupError):
            continue
    raise SystemExit('读不出这个文件，确认是 CSV（不是 xlsx）。Excel 里「另存为 → CSV UTF-8」再试。')


def to_int(v):
    t = str(v or '').strip().replace(',', '').replace(' ', '')
    if not t or t in ('-', '—', '--'):
        return 0
    try:
        return int(float(t))
    except Exception:
        return 0


def main():
    ap = argparse.ArgumentParser(description='平台导出 CSV → 看板 daily JSON')
    ap.add_argument('--csv', required=True, help='CSV 文件路径')
    ap.add_argument('--date', required=True, help='数据日期，YYYY-MM-DD')
    ap.add_argument('--account-id', required=True, help='账号唯一 ID，例如 mp_main')
    ap.add_argument('--platform', required=True,
                    choices=list(PLATFORMS.keys()), help='平台')
    ap.add_argument('--account-name', default='', help='账号显示名')
    ap.add_argument('--fans', type=int, default=0, help='当天粉丝总数（累计值）')
    ap.add_argument('--fans-net', type=int, default=None, help='当天净增，不填就留空')
    ap.add_argument('--post-count', type=int, default=None, help='当天发布条数，不填按 CSV 行数')
    ap.add_argument('--dry-run', action='store_true', help='只打印结果，不写文件')
    args = ap.parse_args()

    try:
        datetime.date.fromisoformat(args.date)
    except ValueError:
        sys.exit('日期格式不对，要 YYYY-MM-DD，例如 2026-12-03')

    if not os.path.isfile(args.csv):
        sys.exit('找不到文件：%s' % args.csv)

    rows, enc = read_rows(args.csv)
    header = rows[0]
    idx = {}
    for i, h in enumerate(header):
        k = norm_key(h)
        if k and k not in idx:
            idx[k] = i
    print('用 %s 读取，共 %d 行数据' % (enc, max(0, len(rows) - 1)))
    print('识别到的列：%s' % (', '.join(sorted(idx.keys())) or '(没有)'))
    if 'title' not in idx:
        print('')
        print('⚠ 没找到「标题」列。表头需要有一列叫 title 或 标题。')
        print('  当前表头：%s' % ' | '.join(header[:8]))
        sys.exit(1)

    contents = []
    for r in rows[1:]:
        if not any((c or '').strip() for c in r):
            continue

        def g(k):
            i = idx.get(k)
            return (r[i].strip() if i is not None and i < len(r) else '')

        title = g('title')
        if not title:
            continue
        pt = g('publishTime') or args.date
        if len(pt) <= 10:
            pt = args.date + ' 00:00'
        cid = g('id') or ('%s-%d' % (args.date.replace('-', ''), len(contents) + 1))
        contents.append({
            'id': str(cid),
            'title': title[:120],
            'publishTime': pt,
            'type': 'article' if args.platform == 'wechat_mp' else (
                'answer' if args.platform == 'zhihu' else 'note'),
            'views': to_int(g('views')),
            'likes': to_int(g('likes')),
            'comments': to_int(g('comments')),
            'collects': to_int(g('collects')),
            'shares': to_int(g('shares')),
            'follows': to_int(g('follows')),
            'url': g('url'),
        })

    if not contents:
        sys.exit('一行有效数据都没读到，检查「标题」列是否有内容')

    account = {
        'accountId': args.account_id,
        'platform': args.platform,
        'accountName': args.account_name or args.account_id,
        'fansTotal': args.fans,
        'fansNet': args.fans_net,
        'fansEstimated': False,
        'postCount': args.post_count if args.post_count is not None else len(contents),
        'privateDomain': None,
        'contents': contents,
    }

    os.makedirs(DAILY, exist_ok=True)
    out_path = os.path.join(DAILY, args.date + '.json')
    data = {'date': args.date, 'accounts': [],
            'meta': {'sources': {args.platform: 'csv-import'}, 'warnings': [],
                     'isFinal': True,
                     'accountStatus': {args.account_id: 'ok'},
                     'noContent': []}}
    if os.path.isfile(out_path):
        try:
            with io.open(out_path, encoding='utf-8') as f:
                old = json.load(f)
            data = old
            data.setdefault('accounts', [])
            data.setdefault('meta', {})
            data['meta'].setdefault('sources', {})[args.platform] = 'csv-import'
        except Exception as e:
            print('⚠ 原有 %s 解析失败，将覆盖（%s）' % (out_path, str(e)[:60]))
            data['accounts'] = []

    # 同账号替换，其他账号保留
    data['accounts'] = [a for a in data['accounts']
                        if a.get('accountId') != args.account_id]
    data['accounts'].append(account)
    data['meta']['isFinal'] = True
    data['meta'].setdefault('accountStatus', {})[args.account_id] = 'ok'

    print('')
    print('账号：%s（%s）' % (account['accountName'], PLATFORMS[args.platform]))
    print('粉丝：%s  |  作品：%d 条  |  阅读合计：%s'
          % (args.fans, len(contents), sum(c['views'] for c in contents)))

    if args.dry_run:
        print('')
        print('（--dry-run，没有写文件）前 3 条预览：')
        for c in contents[:3]:
            print('  %s | 阅读 %s | 赞 %s' % (c['title'][:26], c['views'], c['likes']))
        return

    with io.open(out_path, 'w', encoding='utf-8') as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=1))
    print('')
    print('已写入：%s' % out_path)
    print('下一步：python dashboard/scripts/build_data.py')
    print('然后打开界面刷新首页')


if __name__ == '__main__':
    main()
