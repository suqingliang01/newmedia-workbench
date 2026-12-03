#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Scan local wcplusPro exports for "running" lead-magnet campaigns (PROMO).

Rules mirror the daily-publish automation:
  - group articles by normalized title across ALL edu export dirs
  - keep groups with >=3 total re-posts AND at least one post inside window
  - newest in-window post = current version
  - dedupe against h2 headings of every historical publish package
  - keep only real lead-magnet campaigns (whitelist / blacklist from config.json)

Caches raw meta index in cache/promo_meta.json to make rescans fast.
Pure ASCII source: every Chinese string comes from config.json or \\u escapes.
"""
import json
import os
import re
import sys
import io
import time
from datetime import date, timedelta

if hasattr(sys.stdout, 'buffer'):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')

CJK = re.compile(u'[\u4e00-\u9fff]')
NORM = re.compile(u'[0-9a-zA-Z\u4e00-\u9fff]')
H2 = re.compile(r'<h2[^>]*>([\s\S]*?)</h2>', re.I)
TAG = re.compile(r'<[^>]+>')
SCRIPT = re.compile(r'<script[\s\S]*?</script>', re.I)

SKIP = u'\u5706\u684c\u6d3e'          # other account: AI yuan-zhuo-pai
WS = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(WS)
DL = os.path.join(os.path.expanduser('~'), 'Downloads')
PUBDIR = os.path.join(BASE, u'\u516c\u4f17\u53f7\u6bcf\u65e5\u53d1\u5e03\u5305')
CACHE = os.path.join(WS, 'cache')
META_CACHE = os.path.join(CACHE, 'promo_meta.json')
PAGE_CACHE = os.path.join(CACHE, 'promo_pages.json')
OUT = os.path.join(CACHE, 'promo_scan.json')
CFG = os.path.join(WS, 'config.json')
BRANDS = ['workbuddy', 'kimi', 'gpt', 'gemini', 'codex', 'deepseek', 'chatgpt',
          'claude', 'cursor', u'\u8c46\u5305']


def cjk(s):
    return ''.join(CJK.findall(s or ''))


def norm(s):
    return ''.join(NORM.findall(s or '')).lower()


def load_cfg():
    try:
        return json.load(open(CFG, encoding='utf-8'))
    except Exception:
        return {}


def find_roots():
    rs = []
    try:
        names = sorted(os.listdir(DL))
    except Exception:
        return rs
    for d in names:
        p = os.path.join(DL, d)
        if not os.path.isdir(p) or SKIP in d:
            continue
        for dp, dn, fn in os.walk(p):
            rel = os.path.relpath(dp, p)
            if rel != '.' and rel.count(os.sep) + 1 > 3:
                dn[:] = []
                continue
            if 'meta.json' in fn:
                rs.append(p)
                break
    return rs


def collect_meta(root):
    out = []
    for dp, dn, fn in os.walk(root):
        rel = os.path.relpath(dp, root)
        if rel != '.' and rel.count(os.sep) + 1 > 3:
            dn[:] = []
            continue
        if 'meta.json' in fn:
            out.append(os.path.join(dp, 'meta.json'))
    return out


def build_meta_index(force=False):
    """[{t, pt, p}] for every article in every edu export dir."""
    if not force and os.path.exists(META_CACHE):
        try:
            age = time.time() - os.path.getmtime(META_CACHE)
            if age < 12 * 3600:
                d = json.load(open(META_CACHE, encoding='utf-8'))
                if d.get('rows'):
                    return d
        except Exception:
            pass
    rows = []
    roots = find_roots()
    for r in roots:
        for mp in collect_meta(r):
            try:
                m = json.load(open(mp, encoding='utf-8'))
            except Exception:
                continue
            t = str(m.get('title') or '').strip()
            if not t:
                continue
            rows.append({'t': t, 'pt': str(m.get('publish_time') or ''),
                         'p': os.path.dirname(mp).replace('\\', '/')})
    d = {'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'roots': roots, 'rows': rows}
    os.makedirs(CACHE, exist_ok=True)
    try:
        json.dump(d, open(META_CACHE, 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception:
        pass
    return d


def build_page_index(force=False):
    """{date: [h2 text ...]} for every historical publish package page."""
    if not force and os.path.exists(PAGE_CACHE):
        try:
            if time.time() - os.path.getmtime(PAGE_CACHE) < 12 * 3600:
                d = json.load(open(PAGE_CACHE, encoding='utf-8'))
                if d.get('pages'):
                    return d
        except Exception:
            pass
    pages = []
    if os.path.isdir(PUBDIR):
        for sub in sorted(os.listdir(PUBDIR)):
            d = os.path.join(PUBDIR, sub)
            if not os.path.isdir(d):
                continue
            heads = []
            for f in os.listdir(d):
                if not f.lower().endswith('.html'):
                    continue
                try:
                    s = open(os.path.join(d, f), encoding='utf-8', errors='ignore').read()
                except Exception:
                    continue
                s = SCRIPT.sub(' ', s)
                for h in H2.findall(s):
                    t = norm(TAG.sub('', h))
                    if t:
                        heads.append(t)
            if heads:
                pages.append({'d': sub, 'h': heads})
    d = {'ts': time.strftime('%Y-%m-%d %H:%M:%S'), 'pages': pages}
    os.makedirs(CACHE, exist_ok=True)
    try:
        json.dump(d, open(PAGE_CACHE, 'w', encoding='utf-8'), ensure_ascii=False)
    except Exception:
        pass
    return d


def key_of(title):
    n = norm(title)
    return n[:10] if len(n) >= 8 else (n or (title or '')[:10])


def match_key(title):
    n = norm(title)
    return n[:6] if len(n) >= 6 else n


def count_imgs(p):
    sub = os.path.join(p, 'images')
    if not os.path.isdir(sub):
        return 0
    try:
        return len([f for f in os.listdir(sub)
                    if f.lower().endswith(('.jpg', '.jpeg', '.png', '.gif', '.webp'))])
    except Exception:
        return 0


def body_cn(p):
    ix = os.path.join(p, 'index.html')
    if not os.path.exists(ix):
        return 0
    try:
        s = open(ix, encoding='utf-8', errors='ignore').read()
    except Exception:
        return 0
    return len(cjk(TAG.sub(' ', SCRIPT.sub(' ', s))))


def main():
    t0 = time.time()
    force = '--force' in sys.argv
    days = 62
    for a in sys.argv[1:]:
        if a.isdigit():
            days = int(a)
    cfg = load_cfg()
    pcfg = cfg.get('promo') or {}
    wl = [w for w in (pcfg.get('whiteList') or []) if w]
    bl = [w for w in (pcfg.get('blackList') or []) if w]

    today = date.today()
    start = (today - timedelta(days=days)).isoformat()
    end = today.isoformat()

    meta = build_meta_index(force)
    pidx = build_page_index(force)
    brand_by_day = {}
    for pg in pidx['pages']:
        bs = set()
        for h in pg['h']:
            hl = h.lower()
            for b in BRANDS:
                if b in hl:
                    bs.add(b)
        if bs:
            brand_by_day[pg['d']] = bs
    rows = meta['rows']
    pages = pidx['pages']

    groups = {}
    for r in rows:
        k = key_of(r['t'])
        g = groups.setdefault(k, {'rows': [], 'titles': {}})
        g['rows'].append(r)
        g['titles'][r['t']] = g['titles'].get(r['t'], 0) + 1

    cands = []
    dropped = 0
    for k, g in groups.items():
        alln = len(g['rows'])
        inwin = [x for x in g['rows'] if start <= x['pt'][:10] <= end]
        if alln < 3 or not inwin:
            continue
        latest = max(inwin, key=lambda x: x['pt'])
        title = max(g['titles'].items(), key=lambda kv: kv[1])[0]
        if bl and any(w in title for w in bl):
            dropped += 1
            continue
        kind = 'strong' if (not wl or any(w in title for w in wl)) else 'weak'
        used = []
        mk = match_key(title)
        if len(mk) >= 5:
            for pg in pages:
                if any(mk in h for h in pg['h']):
                    used.append(pg['d'])
        p = latest['p']
        cands.append({
            'title': title,
            'k': k,
            'win': len(inwin),
            'all': alln,
            'last': latest['pt'],
            'path': p,
            'cover': os.path.exists(os.path.join(p, 'cover.jpg')),
            'imgs': count_imgs(p),
            'cn': body_cn(p),
            'used': sorted(set(used)),
            'today': end in set(used),
            'kind': kind,
            'same_brand': sorted(d for d, bs in brand_by_day.items()
                                 if bs & set(b for b in BRANDS if b in title.lower())),
        })

    cands.sort(key=lambda x: (1 if x['today'] else 0, 1 if x['used'] else 0,
                              0 if x['kind'] == 'strong' else 1,
                              1 if x.get('same_brand') else 0,
                              -x['win'], -x['all'], x['last']))

    data = {
        'ts': time.strftime('%Y-%m-%d %H:%M:%S'),
        'window': [start, end],
        'days': days,
        'roots': meta.get('roots', []),
        'metaCount': len(rows),
        'pageCount': len(pages),
        'dropped': dropped,
        'elapsed': round(time.time() - t0, 1),
        'cands': cands,
    }
    os.makedirs(CACHE, exist_ok=True)
    with open(OUT, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print('[promo] %d roots / %d meta / %d pages / %d cands (dropped %d) / %.1fs'
          % (len(data['roots']), len(rows), len(pages), len(cands), dropped,
             time.time() - t0))
    for c in cands[:10]:
        print('  %s win=%d all=%d last=%s cn=%d img=%d used=%s | %s'
              % ('TODAY' if c['today'] else ('USED' if c['used'] else 'NEW  '),
                 c['win'], c['all'], c['last'], c['cn'], c['imgs'],
                 ','.join(c['used']) or '-', c['title']))


if __name__ == '__main__':
    main()
