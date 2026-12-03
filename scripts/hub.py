#!/usr/bin/env python3
"""Knowledge hub backend: link ingest, vault, quote, radar. Pure stdlib, ASCII source."""
import os, re, io, json, time, hashlib, subprocess, sys, urllib.request, urllib.parse
from html.parser import HTMLParser

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VAULT = os.path.join(BASE, 'data', 'vault')
INDEX = os.path.join(VAULT, 'index.json')
TEXTS_PATH = os.path.join(BASE, 'data', 'hub_texts.json')
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36'


def texts():
    try:
        with io.open(TEXTS_PATH, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def ensure():
    if not os.path.isdir(VAULT):
        os.makedirs(VAULT)
    if not os.path.isfile(INDEX):
        with io.open(INDEX, 'w', encoding='utf-8') as f:
            f.write('{"items":[]}')


def load_index():
    ensure()
    try:
        with io.open(INDEX, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {'items': []}


def save_index(d):
    ensure()
    tmp = INDEX + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, INDEX)


def detect(url):
    u = (url or '').lower()
    if 'mp.weixin.qq.com' in u:
        return 'wechat'
    if 'weixin.qq.com/sph/' in u or 'channels.weixin.qq.com' in u:
        return 'channels'
    if 'xiaohongshu.com' in u or 'xhslink.com' in u:
        return 'xhs'
    if 'douyin.com' in u or 'iesdouyin.com' in u:
        return 'douyin'
    if 'bilibili.com' in u or 'b23.tv' in u:
        return 'bilibili'
    if 'zhihu.com' in u:
        return 'zhihu'
    if 'twitter.com' in u or 'x.com/' in u:
        return 'x'
    if 'xiaoyuzhoufm.com' in u or 'podcasts.apple' in u:
        return 'podcast'
    return 'web'


class _Text(HTMLParser):
    SKIP = ('script', 'style', 'noscript', 'svg', 'head')
    BLOCK = ('p', 'div', 'br', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'tr', 'section', 'article')

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag in self.BLOCK:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            if self.skip:
                self.skip -= 1
            return
        if self.skip:
            return
        if tag in self.BLOCK:
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)

    def text(self):
        s = ''.join(self.parts)
        s = s.replace('\xa0', ' ').replace('\u3000', ' ')
        s = re.sub(r'[ \t]+', ' ', s)
        s = re.sub(r'\n\s*\n+', '\n', s)
        return s.strip()


def _http(url, timeout=25):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Language': 'zh-CN,zh;q=0.9'})
    raw = urllib.request.urlopen(req, timeout=timeout).read()
    enc = 'utf-8'
    m = re.search(br'charset=["\']?([\w-]+)', raw[:4096], re.I)
    if m:
        enc = m.group(1).decode('ascii', 'ignore')
    if enc.lower() in ('gb2312', 'gbk'):
        enc = 'gb18030'
    try:
        out = raw.decode(enc)
    except (UnicodeDecodeError, LookupError):
        out = raw.decode('utf-8', 'replace')
    if enc.lower() == 'utf-8' and out.count('\ufffd') > 4:
        for alt in ('gb18030', 'big5'):
            try:
                cand = raw.decode(alt)
                if cand.count('\ufffd') < out.count('\ufffd'):
                    out = cand
                    break
            except Exception:
                pass
    return out


class _WeChatText(HTMLParser):
    BLOCK = ('p', 'div', 'br', 'li', 'h1', 'h2', 'h3', 'section', 'blockquote')

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.parts = []
        self.on = 0
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        if tag == 'div' and self.on == 0:
            if any(k == 'id' and v == 'js_content' for k, v in attrs):
                self.on = 1
                self.depth = 1
                return
        if self.on:
            self.depth += 1
            if tag in self.BLOCK:
                self.parts.append('\n')

    def handle_endtag(self, tag):
        if not self.on:
            return
        if tag in self.BLOCK:
            self.parts.append('\n')
        self.depth -= 1
        if self.depth <= 0:
            self.on = 0

    def handle_data(self, data):
        if self.on:
            self.parts.append(data)

    def text(self):
        s = ''.join(self.parts)
        s = s.replace('\xa0', ' ').replace('\u3000', ' ')
        s = re.sub(r'[ \t]+', ' ', s)
        s = re.sub(r'\n\s*\n+', '\n', s)
        return s.strip()


def _py_playwright():
    cands = [sys.executable,
             os.path.join(os.path.expanduser('~'), '.workbuddy', 'binaries', 'python',
                          'versions', '3.13.12', 'python.exe'),
             'python']
    for exe in cands:
        try:
            r = subprocess.run([exe, '-c', 'import playwright'],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=12)
            if r.returncode == 0:
                return exe
        except Exception:
            pass
    return None


def _browser_fetch(url, platform):
    script = os.path.join(BASE, 'scripts', 'deep_fetch.py')
    if not os.path.isfile(script):
        return {'ok': False, 'error': 'browser fetch script missing', 'url': url, 'platform': platform}
    py = _py_playwright()
    if not py:
        return {'ok': False, 'error': 'playwright unavailable; paste text manually',
                'url': url, 'platform': platform}
    cmd = [py, script, '--url', url, '--platform', platform,
           '--wait', '9000' if platform == 'xhs' else '7000']
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=420, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        out = (r.stdout or b'').decode('utf-8', 'replace').strip()
        if not out:
            return {'ok': False, 'error': 'browser fetch empty: ' + (r.stderr or b'').decode('utf-8', 'replace')[:160],
                    'url': url, 'platform': platform}
        d = json.loads(out.splitlines()[-1])
        if d.get('ok'):
            _txt = d.get('text') or ''
            _title = d.get('title') or ''
            _apponly = ('仅支持在小红书 APP 内查看', '仅支持在小红书APP内查看', '打开 APP 查看', '打开APP查看')
            for _b in _apponly:
                if _b in _txt or _b in _title:
                    return {'ok': False, 'blocked': True, 'appOnly': True, 'url': url, 'platform': platform,
                            'error': '这条笔记被平台设成「仅 App 内查看」，电脑端打不开（页面原话：' + _b + '）。'
                                     '请在小红书 App 里长按复制笔记文字粘进来，或改用抖音/视频号链接。'}
            _block = ('当前笔记暂时无法浏览', '网络存在风险', '请切换可靠网络', '安全限制',
                      '笔记不存在', '内容无法查看', '请稍后再试', '访问频次异常')
            for _b in _block:
                if _b in _txt or _b in _title:
                    return {'ok': False, 'blocked': True, 'url': url, 'platform': platform,
                            'error': '平台限制读取这条内容（页面提示：' + _b + '）。不是没有口播，'
                                     '通常是需要登录、链接里的 token 过期或网络被判定异常。'}
            return {'ok': True, 'url': url, 'platform': platform, 'title': _title,
                    'text': d.get('text') or '', 'chars': d.get('chars') or 0,
                    'deep': d.get('deep') or '', 'elapsed': d.get('elapsed') or 0,
                    'evidence': d.get('evidence') or {}}
        return {'ok': False, 'error': d.get('error') or 'browser fetch failed',
                'url': url, 'platform': platform}
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': 'browser fetch timeout', 'url': url, 'platform': platform}
    except Exception as e:
        return {'ok': False, 'error': str(e)[:200], 'url': url, 'platform': platform}


def fetch(url):
    """Fetch a link and return verbatim-ish text. Never fabricates content."""
    url = (url or '').strip()
    if not url.startswith(('http://', 'https://')):
        return {'ok': False, 'error': 'bad url', 'url': url}
    platform = detect(url)
    if platform in ('xhs', 'douyin', 'channels'):
        return _browser_fetch(url, platform)
    try:
        html = _http(url)
    except Exception as e:
        if platform == 'wechat':
            return _browser_fetch(url, platform)
        return {'ok': False, 'error': str(e)[:200], 'url': url, 'platform': platform}
    title = ''
    m = re.search(r'<title[^>]*>(.*?)</title>', html, re.S | re.I)
    if m:
        title = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', m.group(1))).strip()
    if platform == 'wechat':
        m = re.search(r'id="activity-name"[^>]*>(.*?)</h1>', html, re.S)
        if m:
            title = re.sub(r'<[^>]+>', '', m.group(1)).strip()
    if platform == 'wechat':
        w = _WeChatText()
        try:
            w.feed(html)
            focused = w.text()
        except Exception:
            focused = ''
        if len(focused) > 80:
            text = focused
        else:
            p = _Text()
            p.feed(html)
            text = p.text()
    else:
        p = _Text()
        try:
            p.feed(html)
            text = p.text()
        except Exception as e:
            return {'ok': False, 'error': 'parse: ' + str(e)[:160], 'url': url, 'platform': platform}
    if len(text) < 40:
        got = _browser_fetch(url, platform)
        if got.get('ok'):
            return got
        return {'ok': False, 'error': 'no readable text (possibly login-walled)', 'url': url,
                'platform': platform, 'title': title}
    return {'ok': True, 'url': url, 'platform': platform, 'title': title,
            'text': text[:120000], 'chars': len(text)}


def _slug(s, n=36):
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', '_', s or '').strip(' ._')
    return (s or 'item')[:n]


def save(item):
    """Persist one item as a markdown doc with frontmatter; text kept verbatim."""
    ensure()
    title = (item.get('title') or '').strip() or 'untitled'
    text = item.get('text') or ''
    source = (item.get('source') or item.get('url') or '').strip()
    platform = (item.get('platform') or detect(source) or 'web').strip()
    kind = (item.get('kind') or 'note').strip()
    tags = item.get('tags') or []
    if isinstance(tags, str):
        tags = [t.strip() for t in re.split(r'[,，\s]+', tags) if t.strip()]
    extra = item.get('extra') or {}
    raw = (kind + '|' + source + '|' + title + '|' + text[:200]).encode('utf-8')
    fid = hashlib.md5(raw).hexdigest()[:12]
    ts = time.strftime('%Y-%m-%d %H:%M:%S')
    fm = [
        '---',
        'id: ' + fid,
        'title: ' + json.dumps(title, ensure_ascii=False),
        'kind: ' + kind,
        'platform: ' + platform,
        'source: ' + json.dumps(source, ensure_ascii=False),
        'date: ' + ts,
        'tags: ' + json.dumps(tags, ensure_ascii=False),
        'chars: ' + str(len(text)),
        '---',
        ''
    ]
    for k, v in (extra.items() if isinstance(extra, dict) else []):
        fm.insert(-2, k + ': ' + json.dumps(v, ensure_ascii=False))
    fn = _slug(title) + '-' + fid + '.md'
    fp = os.path.join(VAULT, fn)
    with io.open(fp, 'w', encoding='utf-8') as f:
        f.write('\n'.join(fm) + text)
    idx = load_index()
    rec = {'id': fid, 'title': title, 'kind': kind, 'platform': platform,
           'source': source, 'date': ts, 'tags': tags, 'chars': len(text), 'file': fn}
    if isinstance(extra, dict):
        rec['extra'] = extra
    idx['items'] = [x for x in idx.get('items', []) if x.get('id') != fid]
    idx['items'].insert(0, rec)
    save_index(idx)
    return {'ok': True, 'id': fid, 'file': fn, 'title': title, 'chars': len(text)}


def _parse_doc(fp):
    with io.open(fp, encoding='utf-8') as f:
        raw = f.read()
    meta = {}
    body = raw
    if raw.startswith('---'):
        m = re.match(r'^---\n(.*?)\n---\n?', raw, re.S)
        if m:
            body = raw[m.end():]
            for line in m.group(1).split('\n'):
                if ':' not in line:
                    continue
                k, v = line.split(':', 1)
                k, v = k.strip(), v.strip()
                try:
                    meta[k] = json.loads(v)
                except Exception:
                    meta[k] = v
    return meta, body


def get(fid):
    ensure()
    idx = load_index()
    rec = None
    for x in idx.get('items', []):
        if x.get('id') == fid:
            rec = x
            break
    if not rec:
        return {'ok': False, 'error': 'not found'}
    fp = os.path.join(VAULT, rec['file'])
    if not os.path.isfile(fp):
        return {'ok': False, 'error': 'file missing'}
    meta, body = _parse_doc(fp)
    known = ('title', 'content_summary', 'visual_summary', 'evidence',
             'audience', 'scene', 'pain', 'emotion', 'hook', 'one_liner',
             'source_title', 'deep', 'visual_detail', 'why_viral', 'how_to_learn')
    extra = meta.get('extra') if isinstance(meta.get('extra'), dict) else {}
    for k in known:
        if k in meta and k not in extra:
            extra[k] = meta[k]
    # Legacy saves wrote extra fields AFTER the closing '---' marker.
    if len(extra) < 3:
        for line in body.split('\n')[:60]:
            if ':' not in line:
                continue
            k, v = line.split(':', 1)
            k, v = k.strip(), v.strip()
            if k in known and v[:1] in ('"', '[', '{'):
                try:
                    extra[k] = json.loads(v)
                except Exception:
                    extra[k] = v
    if extra:
        meta['extra'] = extra
    lines = body.split('\n')
    return {'ok': True, 'meta': meta, 'text': body, 'lines': [{'n': i + 1, 't': v} for i, v in enumerate(lines)]}


def list_items(kind='', q='', limit=120):
    idx = load_index()
    items = idx.get('items', [])
    if kind:
        items = [x for x in items if x.get('kind') == kind]
    if q:
        ql = q.lower()
        items = [x for x in items if ql in (x.get('title') or '').lower()
                 or ql in (x.get('source') or '').lower()
                 or any(ql in str(t).lower() for t in (x.get('tags') or []))]
    return items[:limit]


def remove(fid):
    idx = load_index()
    hit = None
    for x in idx.get('items', []):
        if x.get('id') == fid:
            hit = x
            break
    if not hit:
        return {'ok': False, 'error': 'not found'}
    fp = os.path.join(VAULT, hit['file'])
    if os.path.isfile(fp):
        os.remove(fp)
    idx['items'] = [x for x in idx.get('items', []) if x.get('id') != fid]
    save_index(idx)
    return {'ok': True}


RSS = [
    ('36kr', 'https://36kr.com/feed'),
    ('jiqizhixin', 'https://www.jiqizhixin.com/rss'),
    ('sspai', 'https://sspai.com/feed'),
    ('ithome', 'https://www.ithome.com/rss/'),
]


class _RSS(HTMLParser):
    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.items = []
        self.cur = None
        self.tag = ''

    def handle_starttag(self, tag, attrs):
        if tag == 'item':
            self.cur = {}
        if self.cur is not None:
            self.tag = tag

    def handle_endtag(self, tag):
        if tag == 'item' and self.cur is not None:
            self.items.append(self.cur)
            self.cur = None
            self.tag = ''

    def handle_data(self, data):
        if self.cur is not None and self.tag and data.strip():
            self.cur[self.tag] = (self.cur.get(self.tag) or '') + data.strip()


def radar(keywords='', limit=30):
    kws = [k.strip().lower() for k in re.split(r'[,，\s]+', keywords or '') if k.strip()]
    out, errors = [], []
    for name, url in RSS:
        try:
            xml = _http(url, 15)
            p = _RSS()
            p.feed(xml)
            for it in p.items:
                title = (it.get('title') or '').strip()
                link = (it.get('link') or '').strip()
                desc = re.sub(r'<[^>]+>', '', it.get('description') or '')[:300]
                if kws and not any(k in (title + ' ' + desc).lower() for k in kws):
                    continue
                out.append({'feed': name, 'title': title, 'link': link, 'desc': desc,
                            'date': it.get('pubDate') or ''})
        except Exception as e:
            errors.append(name + ': ' + str(e)[:100])
    return {'ok': True, 'items': out[:limit], 'errors': errors, 'generatedAt': time.strftime('%Y-%m-%d %H:%M:%S')}
