# -*- coding: utf-8 -*-
"""Patch publishTime for WeChat-MP rows by reading each article page.

The MP backend list only exposes a DATE (发表时间：2026-11-19); the exact
HH:MM lives in the article page as `var createTime = '2026-11-19 10:07'`.
This script walks data/index.json + data/daily/*.json, and for every
wechat_mp content whose publishTime ends with '00:00' (i.e. the date-only
placeholder) it fetches the article and writes the real minute back.

Results are cached in scripts/_ptime_patch.json so repeated runs are cheap.
"""
import json, io, os, re, sys, time, glob, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CACHE = os.path.join(HERE, '_ptime_patch.json')
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36'

for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
    os.environ.pop(k, None)


def load_cache():
    if os.path.isfile(CACHE):
        try:
            with io.open(CACHE, encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_cache(d):
    tmp = CACHE + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as f:
        f.write(json.dumps(d, ensure_ascii=False, indent=1))
    os.replace(tmp, CACHE)


def fetch_time(url, cache):
    if url in cache:
        return cache[url]
    val = ''
    try:
        req = urllib.request.Request(url, headers={'User-Agent': UA})
        h = urllib.request.urlopen(req, timeout=25).read().decode('utf-8', 'ignore')
        m = re.search(r"var createTime = '(\d{4}-\d{2}-\d{2} \d{2}:\d{2})'", h)
        if not m:
            # 2026-11-21：新版文章页没有 var createTime，改成 create_time: 'YYYY-MM-DD HH:MM'
            m = re.search(r"create_time:\s*'(\d{4}-\d{2}-\d{2} \d{2}:\d{2})'", h)
        if not m:
            m = re.search(r'var ct = "(\d{10})"', h)
            if m:
                val = time.strftime('%Y-%m-%d %H:%M', time.localtime(int(m.group(1))))
        else:
            val = m.group(1)
    except Exception as e:
        sys.stderr.write('fetch fail %s: %s\n' % (url[:60], str(e)[:80]))
    cache[url] = val
    return val


def needs_patch(pt):
    """需要补时分：只有日期（2026-11-01）或兜底成 00:00 的，都算缺失。
    2026-11-21 踩坑：原来只判 endswith('00:00')，把「只有日期」的 88 条全漏了。"""
    if not isinstance(pt, str) or not pt.strip():
        return True
    if ':' not in pt:
        return True
    return pt.endswith('00:00')


def main():
    dry = '--dry' in sys.argv
    only = [a for a in sys.argv[1:] if re.match(r'^\d{4}-\d{2}-\d{2}$', a)]
    cache = load_cache()
    changed = 0
    tried = 0
    files = [os.path.join(ROOT, 'data', 'index.json')] + sorted(glob.glob(os.path.join(ROOT, 'data', 'daily', '*.json')))
    payloads = []
    for fp in files:
        try:
            with io.open(fp, encoding='utf-8') as f:
                payloads.append((fp, json.load(f)))
        except Exception as e:
            sys.stderr.write('skip %s: %s\n' % (fp, str(e)[:80]))

    for fp, d in payloads:
        days = d.get('days') or ([d] if d.get('date') else [])
        local = 0
        for day in days:
            if only and str(day.get('date')) not in only:
                continue
            for a in (day.get('accounts') or []):
                if a.get('platform') != 'wechat_mp':
                    continue
                for c in (a.get('contents') or []):
                    pt = c.get('publishTime')
                    if not needs_patch(pt):
                        continue
                    url = str(c.get('url') or '')
                    if not url.startswith('http'):
                        continue
                    tried += 1
                    real = fetch_time(url, cache)
                    # ★只接受与条目日期一致的时间：同名文章会跨天重发，链接可能指向另一天的副本，
                    #   写进去会造成「内容日期越界」（2026-11-21 踩过，11-01 的文章被写成 11-06 12:00）
                    if real and real[:10] != pt[:10]:
                        real = ''
                    if real:
                        c['publishTime'] = real
                        local += 1
                        changed += 1
                        print('  %s -> %s | %s' % (pt, real, str(c.get('title'))[:24]))
                    time.sleep(0.4)
        if local and not dry:
            tmp = fp + '.tmp'
            with io.open(tmp, 'w', encoding='utf-8') as f:
                f.write(json.dumps(d, ensure_ascii=False, indent=1))
            os.replace(tmp, fp)
            print('  saved %s (%d rows)' % (os.path.basename(fp), local))
    if not dry:
        save_cache(cache)
    print('\n== tried %d, patched %d, cache %d, dry=%s' % (tried, changed, len(cache), dry))


if __name__ == '__main__':
    main()
