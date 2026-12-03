# -*- coding: utf-8 -*-
"""把视频号手工采集的分享链接回填进 index.json 与 data/daily/*.json。

视频号没有公开外链，只能在「视频管理 → 悬停 → 分享 → 复制视频链接」拿到
形如 https://weixin.qq.com/sph/<code> 的短链（随机码，无法按 feedID 拼）。
把链接按 {rows:[{title, href}]} 攒在 scripts/_ch_links.txt，本脚本按标题匹配回填。
幂等：只填空缺或占位的 url。
"""
import glob
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
SCRIPTS = os.path.join(ROOT, 'scripts')


def load_links():
    p = os.path.join(SCRIPTS, '_ch_links.txt')
    if not os.path.exists(p):
        return {}
    d = json.load(open(p, encoding='utf-8'))
    return {(r.get('title') or '').strip(): r.get('href')
            for r in d.get('rows') or [] if r.get('href')}


def load_pinned():
    """按「日期 + 标题」精确锁定的链接。
    用于标题无辨识力的情况（描述只有话题词，strip_topics 后标题成了 '#科研'），
    这种标题走模糊匹配会串到别的视频，只能按日期钉死。"""
    p = os.path.join(SCRIPTS, '_ch_links_pinned.json')
    if not os.path.exists(p):
        return {}
    d = json.load(open(p, encoding='utf-8'))
    return {(r.get('date'), (r.get('title') or '').strip()): r.get('href')
            for r in d if r.get('href')}


def match(title, links):
    if not title or not links:
        return None
    if title in links:
        return links[title]
    key = title[:10]
    for k, v in links.items():
        if k[:10] == key or (len(key) >= 6 and (key in k or k in title)):
            return v
    nk = re.sub(r'[\s\W_]+', '', title)[:12]
    for k, v in links.items():
        if re.sub(r'[\s\W_]+', '', k)[:12] == nk:
            return v
    return None


def load_ptime_pinned():
    """按「日期 + 标题前缀」钉死的发布时间。
    _ch_single.txt 只有日期，精确时分只能从「视频管理」列表页读（2026年11月16日 18:00），
    每次 build 都会把它冲回 00:00，所以在 build 之后用这张表补回来。"""
    p = os.path.join(SCRIPTS, '_ch_ptime_pinned.json')
    if not os.path.exists(p):
        return []
    return json.load(open(p, encoding='utf-8'))


def main():
    links = load_links()
    pinned = load_pinned()
    pt = load_ptime_pinned()
    if not links and not pinned:
        print('没有 _ch_links.txt / _ch_links_pinned.json 或内容为空')
        return
    files = [os.path.join(DATA, 'index.json')] + sorted(glob.glob(os.path.join(DATA, 'daily', '*.json')))
    total = 0
    npt = 0
    for fp in files:
        obj = json.load(open(fp, encoding='utf-8'))
        n = 0
        for day in obj.get('days') or ([obj] if obj.get('accounts') else []):
            for a in day.get('accounts') or []:
                if a.get('platform') != 'channels':
                    continue
                for c in a.get('contents') or []:
                    t = (c.get('title') or '').strip()
                    for row in pt:
                        if row.get('date') != day.get('date'):
                            continue
                        if not t.startswith(row.get('title') or ''):
                            continue
                        pt_now = c.get('publishTime') or ''
                        if ((':' not in pt_now) or pt_now.endswith('00:00')) and row.get('ptime'):
                            c['publishTime'] = row['ptime']
                            npt += 1
                    if (c.get('url') or '').startswith('http'):
                        continue
                    hit = pinned.get((day.get('date'), t)) or match(t, links)
                    if hit:
                        c['url'] = hit
                        n += 1
        if n or npt:
            json.dump(obj, open(fp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            print('%-28s 回填链接 %d 条 / 补时分 %d 条' % (os.path.basename(fp), n, npt))
            total += n
            npt = 0
    print('--- 合计回填链接 %d 条（链接库 %d 条）' % (total, len(links)))


if __name__ == '__main__':
    main()
