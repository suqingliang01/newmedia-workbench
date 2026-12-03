#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Build a read-only search index over everything the studio already produced.

Sources (relative to the workspace root):
  内容工厂/01_每日选题/candidates_*.json    daily topic candidates
  内容工厂/02_成稿/<slug>/                  finished drafts (folder name = title)
  内容工厂/03_数据看板/data/index.json      published posts with metrics
  内容工厂/03_数据看板/data/review/*.md      monthly report conclusions

Output: 新媒体创作工作台/data/search.json
No writes to the sources; safe to run at any time.
"""

import argparse
import glob
import io
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
ROOT = os.path.dirname(APP)
FACTORY = os.path.join(ROOT, '内容工厂')
OUT = os.path.join(APP, 'data', 'search.json')
TOPICS = os.path.join(ROOT, 'ql-dashboard', 'scripts', 'topics.json')

PF_CN = {'xiaohongshu': '小红书', 'douyin': '抖音', 'channels': '视频号',
         'wechat_mp': '公众号', 'zhihu': '知乎'}
KIND_CN = {'topic': '选题', 'draft': '成稿', 'post': '已发布', 'conclusion': '结论'}


def load_json(path, default=None):
    try:
        with io.open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def topic_rules():
    return load_json(TOPICS, {}) or {}


def classify(title, rules):
    t = (title or '').lower()
    best, best_score = '', 0
    for name, kws in rules.items():
        sc = sum(len(k) for k in kws if k.lower() in t)
        if sc >= best_score and sc > 0:
            best, best_score = name, sc
    return best


TITLE_KEYS = ('t', 'title', 'name', 'pick')
URL_KEYS = ('url', 'src', 'srcUrl', 'link', 'href')


def _walk_titles(node, day, fp, out, rules, depth=0):
    """Tolerant walker: the candidate JSON schema changed several times."""
    if depth > 6:
        return
    if isinstance(node, dict):
        title = ''
        for k in TITLE_KEYS:
            v = node.get(k)
            if isinstance(v, str) and len(v.strip()) >= 6:
                title = v.strip()
                break
        if title and (re.match(r'^[A-Za-z_\-]+-?\d*$', title.strip())
                      or title.strip().upper() in ('OFFICIAL', 'PROMO', 'SUBMIT', 'HIRE', 'SKILL', 'TOOL')):
            title = ''
        if title:
            url = ''
            for k in URL_KEYS:
                v = node.get(k)
                if isinstance(v, str) and v.startswith('http'):
                    url = v
                    break
            snippet = ''
            facts = node.get('facts')
            if isinstance(facts, list) and facts:
                snippet = '；'.join(str(x) for x in facts[:2])[:160]
            elif isinstance(node.get('why'), str):
                snippet = node['why'][:160]
            out.append({'t': title[:120], 'k': 'topic', 'acc': '', 'pf': '公众号',
                        'd': day, 'v': None, 'u': url, 'p': fp, 's': snippet,
                        'tag': classify(title, rules)})
        for v in node.values():
            _walk_titles(v, day, fp, out, rules, depth + 1)
    elif isinstance(node, list):
        for v in node:
            _walk_titles(v, day, fp, out, rules, depth + 1)


def from_candidates(rules):
    out = []
    files = sorted(glob.glob(os.path.join(FACTORY, '01_每日选题', 'candidates_*.json')))
    for fp in files[-240:]:
        d = load_json(fp, {}) or {}
        day = (d.get('date') or '')
        if not day:
            s2 = re.sub(r'\D', '', os.path.basename(fp))
            if len(s2) >= 8:
                day = '%s-%s-%s' % (s2[:4], s2[4:6], s2[6:8])
        day = str(day)[:10]
        _walk_titles({k: v for k, v in d.items() if k not in ('date', 'phase', 'stage', 'env')},
                     day, fp, out, rules)
    return out


def from_drafts(rules):
    out = []
    base = os.path.join(FACTORY, '02_成稿')
    if not os.path.isdir(base):
        return out
    for name in sorted(os.listdir(base)):
        full = os.path.join(base, name)
        if not os.path.isdir(full):
            continue
        m = re.search(r'(\d{4})-?(\d{2})-?(\d{2})$', name) or re.search(r'(20\d{6})', name)
        day = ''
        if m:
            g = [x for x in m.groups() if x]
            if len(g) >= 3:
                day = '%s-%s-%s' % (g[0], g[1], g[2])
            else:
                s = g[0]
                day = '%s-%s-%s' % (s[:4], s[4:6], s[6:8])
        title = re.sub(r'-20\d{6}$', '', name).replace('-', ' ')
        out.append({'t': title, 'k': 'draft', 'acc': '', 'pf': '',
                    'd': day, 'v': None, 'u': '', 'p': full,
                    's': '本地成稿目录：' + name, 'tag': classify(title, rules)})
    return out


def from_published(rules):
    out = []
    d = load_json(os.path.join(FACTORY, '03_数据看板', 'data', 'index.json'), {}) or {}
    for day in d.get('days') or []:
        for acc in day.get('accounts') or []:
            for c in acc.get('contents') or []:
                title = (c.get('title') or '').strip()
                if not title:
                    continue
                out.append({'t': title, 'k': 'post',
                            'acc': acc.get('accountName') or '',
                            'pf': PF_CN.get(acc.get('platform'), acc.get('platform') or ''),
                            'd': (c.get('publishTime') or '')[:10],
                            'v': c.get('views') or 0, 'u': c.get('url') or '', 'p': '',
                            's': '', 'tag': classify(title, rules)})
    return out


def from_reviews(rules):
    out = []
    for fp in sorted(glob.glob(os.path.join(FACTORY, '03_数据看板', 'data', 'review', '*.md'))):
        period = os.path.splitext(os.path.basename(fp))[0]
        try:
            text = io.open(fp, encoding='utf-8').read()
        except Exception:
            continue
        for line in text.split('\n'):
            line = line.strip()
            if not line or len(line) < 12:
                continue
            if ('结论' not in line) and ('判断' not in line):
                continue
            clean = re.sub(r'[*#>|]', '', line).strip()
            if len(clean) < 12:
                continue
            out.append({'t': clean[:80], 'k': 'conclusion', 'acc': '', 'pf': '',
                        'd': '', 'v': None, 'u': '', 'p': fp,
                        's': period + ' 月报判断', 'tag': classify(clean, rules)})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--quiet', action='store_true')
    a = ap.parse_args()

    rules = topic_rules()
    parts = [('topic', from_candidates(rules)), ('draft', from_drafts(rules)),
             ('post', from_published(rules)), ('conclusion', from_reviews(rules))]

    seen, items = set(), []
    for kind, rows in parts:
        for r in rows:
            key = (r['t'], r.get('u') or r.get('p') or '')
            if key in seen:
                continue
            seen.add(key)
            items.append(r)

    items.sort(key=lambda x: (x.get('d') or '', x['t']), reverse=True)
    payload = {'updatedAt': time.strftime('%Y-%m-%d %H:%M:%S'),
               'count': len(items),
               'byKind': {k: len(v) for k, v in parts},
               'items': items}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    if os.path.isfile(OUT):
        os.remove(OUT)
    with io.open(OUT, 'w', encoding='utf-8') as f:
        json.dump(payload, f, ensure_ascii=False, separators=(',', ':'))

    if not a.quiet:
        print('indexed %d items' % len(items))
        for k, n in payload['byKind'].items():
            print('  %-12s %d' % (KIND_CN.get(k, k), n))
        print('size %.1f MB' % (os.path.getsize(OUT) / 1048576.0))


if __name__ == '__main__':
    main()
