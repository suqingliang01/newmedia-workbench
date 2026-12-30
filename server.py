#!/usr/bin/env python3
"""Local topics service for the new-media workbench.
Serves index.html and /api/topics (xhs from Feishu via lark-cli, gzh via local LLM pool).
All user-facing Chinese text lives in config.json, so this file stays pure ASCII.
"""
import json, os, sys, subprocess, tempfile, time, datetime, io, shutil, glob, re, hashlib, base64, mimetypes, socket
import threading
import html as htmlmod
from html.parser import HTMLParser
import urllib.request
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.path.join(BASE, 'config.json')
LOG_PATH = os.path.join(BASE, 'service.log')
# 看板数据：兼容两种放置方式
#   1) 与工作台同级：../ql-dashboard/data/index.json
#   2) 内置在本目录：./dashboard/data/index.json（clone 仓库后跑 build_data.py 就落这里）
_DASH_CANDIDATES = [
    os.path.join(os.path.dirname(BASE), 'ql-dashboard', 'data', 'index.json'),
    os.path.join(BASE, 'dashboard', 'data', 'index.json'),
]
DASH_PATH = next((p for p in _DASH_CANDIDATES if os.path.isfile(p)), _DASH_CANDIDATES[0])
# 复盘/内容日志：优先仓库内置 dashboard/data，兼容旧的外部 ql-dashboard 目录
_DASHROOT = (os.path.join(BASE, 'dashboard', 'data')
             if os.path.isdir(os.path.join(BASE, 'dashboard', 'data'))
             else os.path.join(os.path.dirname(BASE), 'ql-dashboard', 'data'))
RDIR = os.path.join(_DASHROOT, 'review')
CLOG = os.path.join(_DASHROOT, 'content_log.json')
SEARCH_JSON = os.path.join(BASE, 'data', 'search.json')
_SEARCH_CACHE = {'mtime': 0, 'data': None}
RSCRIPTS = os.path.join(os.path.dirname(BASE), 'ql-dashboard', 'scripts')
sys.path.insert(0, os.path.join(BASE, 'scripts'))
try:
    import hub as HUB
except Exception as _hub_err:
    HUB = None
    print('[WARN] hub module load failed: %s' % _hub_err, file=sys.stderr)

_UB = os.path.join(os.path.expanduser('~'), '.workbuddy', 'binaries', 'node')
CLI_DIR = os.path.join(_UB, 'cli-connector-packages')
APP_ROOT = os.path.dirname(os.path.dirname(BASE))
NODE_DIR = ''
# 便携版优先用包内自带 Node，换电脑不用另装；开发机再回落到本机 Node
for _d in (os.path.join(APP_ROOT, 'runtime', 'node'),
           os.path.join(APP_ROOT, 'runtime'),
           os.path.join(BASE, 'runtime')):
    if os.path.isfile(os.path.join(_d, 'node.exe')):
        NODE_DIR = _d
        break
if not NODE_DIR:
    for _d in sorted(glob.glob(os.path.join(_UB, 'versions', '*'))):
        if os.path.isfile(os.path.join(_d, 'node.exe')):
            NODE_DIR = _d
            break


def log(msg):
    try:
        with io.open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(time.strftime('%Y-%m-%d %H:%M:%S') + ' ' + str(msg) + '\n')
    except Exception:
        pass


def _node_exe():
    """Absolute path of node.

    Scheduled-task launches do not always have node on PATH; prefer the bundled runtime
    (NODE_DIR) and only then fall back to whatever PATH resolves to.
    """
    if NODE_DIR:
        exe = os.path.join(NODE_DIR, 'node.exe')
        if os.path.isfile(exe):
            return exe
    return shutil.which('node') or 'node'


def load_cfg():
    # 首次运行：没有 config.json 就自动从模板生成，避免一上来就 FileNotFoundError
    if not os.path.isfile(CFG_PATH):
        ex = os.path.join(BASE, 'config.example.json')
        if os.path.isfile(ex):
            import shutil as _sh
            try:
                _sh.copyfile(ex, CFG_PATH)
            except Exception as e:
                raise SystemExit('\n[启动失败] 无法生成 config.json：%s\n' % e)
            print('')
            print('  [首次启动] 没找到 config.json，已自动复制 config.example.json 生成一份。')
            print('  里面飞书 token、模型接口都是占位符——界面能正常打开，但要接真实数据')
            print('  需要按 README 把它们换成你自己的。文件位置：')
            print('  ' + CFG_PATH)
            print('')
        else:
            raise SystemExit(
                '\n[启动失败] 缺少 config.json，也没有 config.example.json。\n'
                '请确认命令是在解压后的项目根目录执行的（能看到 server.py 的那一层）。\n'
                '当前工作目录：' + BASE + '\n')
    with io.open(CFG_PATH, encoding='utf-8') as f:
        return json.load(f)


CFG = load_cfg()
PORT = int(CFG.get('port', 8765))

# ---------- 多平台发布引擎（本机 Node 服务 yxer-multi） ----------
PUB_PORT = int(CFG.get('pub_port', 3210))


def _find_pub_dir():
    """发布引擎位置：仓库内置 engine/yxer-multi，也兼容外部目录与 NMC_PUB_DIR 环境变量。"""
    cands = [os.environ.get('NMC_PUB_DIR') or '',
             os.path.join(BASE, 'engine', 'yxer-multi'),   # 仓库内置（推荐）
             os.path.join(BASE, 'yxer-multi'),
             os.path.join(os.path.dirname(BASE), 'yxer-multi'),
             os.path.join(APP_ROOT, 'yxer-multi')]
    for _c in cands:
        if _c and os.path.isfile(os.path.join(_c, 'server.js')):
            return _c
    return cands[1]


PUB_DIR = _find_pub_dir()
PUB_UP = os.path.join(BASE, 'data', 'pub_uploads')
PUB_BASE = 'http://127.0.0.1:%d' % PUB_PORT


def now_str():
    return time.strftime('%Y-%m-%d %H:%M')


# ---------------- result cache (so opening the page is instant) ----------------
CACHE_DIR = os.path.join(BASE, 'cache')
CARD_ROOT = os.path.join(BASE, 'out', 'cards')
XHS_TTL = 600          # seconds; xhs is cheap, refresh at most every 10 min automatically
GZH_KEEP_DAYS = 7      # keep per-day gzh result files this long


def _cache_path(name):
    try:
        if not os.path.isdir(CACHE_DIR):
            os.makedirs(CACHE_DIR)
    except Exception:
        return None
    return os.path.join(CACHE_DIR, name)


def read_cache(path, max_age):
    if not path or not os.path.isfile(path):
        return None
    try:
        if max_age is not None and (time.time() - os.path.getmtime(path)) > max_age:
            return None
        with io.open(path, encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get('data'), dict) and d['data']:
            return d['data']
    except Exception:
        return None
    return None


def write_cache(path, data):
    if not path:
        return
    try:
        tmp = path + '.tmp'
        with io.open(tmp, 'w', encoding='utf-8') as f:
            f.write(json.dumps({'ts': time.time(), 'data': data}, ensure_ascii=False))
        os.replace(tmp, path)
    except Exception as e:
        log('[WARN] cache write failed: %s' % str(e)[:120])


def cleanup_gzh_cache(keep_name):
    cutoff = time.time() - GZH_KEEP_DAYS * 86400
    try:
        for p in glob.glob(os.path.join(CACHE_DIR, 'gzh-*.json')):
            if os.path.basename(p) == keep_name:
                continue
            if os.path.getmtime(p) < cutoff:
                os.remove(p)
    except Exception:
        pass


def find_lark():
    cands = [
        os.path.join(CLI_DIR, 'lark-cli.cmd'),
        os.path.join(CLI_DIR, 'lark-cli'),
    ]
    for p in cands:
        if p and os.path.isfile(p):
            return p
    for name in ('lark-cli.cmd', 'lark-cli'):
        p = shutil.which(name)
        if p:
            return p
    return None


def child_env():
    env = os.environ.copy()
    parts = [p for p in (CLI_DIR, NODE_DIR) if p]
    old = env.get('PATH', '')
    env['PATH'] = ';'.join(parts + ([old] if old else []))
    return env


_LARK_LOCKS = {}
_LARK_GUARD = threading.Lock()


def _lark_lock(bt, tb, offset):
    """One lock per (base, table, page): concurrent callers must not share a dump file."""
    key = '%s|%s|%d' % (bt, tb, offset)
    with _LARK_GUARD:
        lk = _LARK_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _LARK_LOCKS[key] = lk
        return lk


def run_lark(offset, out_path, base=None, table=None):
    """Dump one page of a Feishu table through lark-cli and return the parsed rows.

    Callers used to share one temp path per table, so a second refresh deleted the first
    dump while lark-cli was still writing it: the process exited 5 with empty stdout and
    the page showed 502 until the next refresh won the race. Serialise per page, write to
    a run-unique file, then swap it in as the canonical dump (topic_borrow globs for it).
    """
    cli = find_lark()
    if not cli:
        raise RuntimeError('lark-cli not found (CLI_DIR=%s)' % CLI_DIR)
    fs = CFG['feishu']
    bt = base or fs['baseToken']
    tb = table or fs['tableId']
    limit = int(fs.get('pageSize', 2000))
    stem = os.path.splitext(out_path)[0]
    err = ''

    with _lark_lock(bt, tb, offset):
        for attempt in (0, 1):
            run_path = '%s.%d%d.ndjson' % (stem, int(time.time() * 1000) % 1000000, attempt)
            run_manifest = os.path.splitext(run_path)[0] + '.manifest.json'
            cmd = ('"%s" base +record-list --base-token %s --table-id %s --offset %d '
                   '--limit %d --format ndjson --output "%s" --overwrite --as user' % (
                       cli, bt, tb, offset, limit, run_path))
            r = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=120, env=child_env())
            if os.path.isfile(run_path):
                if not os.path.isfile(out_path):
                    try:
                        os.remove(out_path)
                    except Exception:
                        pass
                try:
                    os.replace(run_path, out_path)
                except Exception:
                    pass
                for leftover in (run_manifest, run_path):
                    try:
                        if os.path.isfile(leftover):
                            os.remove(leftover)
                    except Exception:
                        pass
                break
            err = 'rc=%s stdout=%s stderr=%s' % (
                r.returncode,
                (r.stdout or b'').decode('utf-8', 'replace')[:200].replace('\n', ' '),
                (r.stderr or b'').decode('utf-8', 'replace')[-200:].replace('\n', ' '))
            time.sleep(0.6)
        else:
            log('[WARN] lark-cli failed table=%s offset=%d %s out=%s' % (tb, offset, err, out_path))
            raise RuntimeError('lark-cli produced no output at offset %d; %s' % (offset, err))

    rows = []
    with io.open(out_path, encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    return rows


def to_int(v):
    try:
        return int(float(v))
    except Exception:
        return 0


def _seen_path(ns='xhs'):
    return _cache_path('%s_seen.json' % ns)


def load_seen(ns='xhs'):
    p = _seen_path(ns)
    if not p or not os.path.isfile(p):
        return {}
    try:
        with io.open(p, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_seen(seen, ns='xhs'):
    p = _seen_path(ns)
    if not p:
        return
    # keep everything (bootstrap values are publish dates and may be old);
    # only cap the total size, dropping the oldest first-seen entries.
    items = [(k, v) for k, v in seen.items() if isinstance(v, str)]
    if len(items) > 20000:
        items.sort(key=lambda kv: kv[1])
        items = items[-20000:]
    seen = dict(items)
    try:
        tmp = p + '.tmp'
        with io.open(tmp, 'w', encoding='utf-8') as f:
            f.write(json.dumps(seen, ensure_ascii=False))
        os.replace(tmp, p)
    except Exception as e:
        log('[WARN] seen save failed: %s' % str(e)[:120])


URL_RE = re.compile(r'https?://[^\s\]\)\}\"\'<>\u3000\u3001\uff0c\uff1b\uff08\uff09\u2018\u2019\u201c\u201d]+')


def clean_url(v):
    s = str(v or '')
    m = URL_RE.search(s)
    if not m:
        return ''
    return m.group(0).rstrip('.,;:')


def row_key(r):
    u = clean_url(r.get(u'\u7b14\u8bb0\u94fe\u63a5'))
    if u:
        return u
    return ((r.get(u'\u535a\u4e3b\u540d\u79f0') or '') + '|' + (r.get(u'\u6807\u9898') or ''))[:180]


def _counts_path(ns='xhs'):
    return _cache_path('%s_counts.json' % ns)


def load_counts(ns='xhs'):
    p = _counts_path(ns)
    if not p or not os.path.isfile(p):
        return {}
    try:
        with io.open(p, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_counts(d, ns='xhs'):
    p = _counts_path(ns)
    if not p:
        return
    try:
        tmp = p + '.tmp'
        with io.open(tmp, 'w', encoding='utf-8') as f:
            f.write(json.dumps(d, ensure_ascii=False))
        os.replace(tmp, p)
    except Exception as e:
        log('[WARN] counts save failed: %s' % str(e)[:120])


def detect_batch_start(rows, today):
    """Start index of the newest appended batch.

    The table is roughly ordered by publish date ascending, so a fresh collection
    batch sits at the tail and its publish dates are all recent (within ~10 days).
    We walk back while dates stay recent; a very large result is distrusted.
    """
    lo = today - datetime.timedelta(days=10)
    k = len(rows)
    while k > 0:
        s = str(rows[k - 1].get(u'\u53d1\u5e03\u65f6\u95f4') or '')[:10]
        try:
            d = datetime.date(int(s[0:4]), int(s[5:7]), int(s[8:10]))
        except Exception:
            k -= 1
            continue
        if d < lo:
            break
        k -= 1
    n = len(rows) - k
    if n <= 0 or n > 400:
        return len(rows)
    return k


SEEN_TOPICS_PATH = os.path.join(CACHE_DIR, 'topics_seen.json')


def _seen_topics_load():
    try:
        with io.open(SEEN_TOPICS_PATH, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _seen_topics_save(d):
    try:
        with io.open(SEEN_TOPICS_PATH, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False)
    except Exception:
        pass


def _topic_key(item):
    """Identity of one candidate: its link. Same title on another link counts as new."""
    u = (item.get('url') or item.get('srcUrl') or '').strip().rstrip('/')
    if u:
        return u
    t = (item.get('t') or '').strip()
    return ('t:' + t) if t else ''



def _child_python():
    """Interpreter to use for helper scripts.

    The service is often started with pythonw.exe (no console). A pythonw child can die
    during interpreter init without writing anything at all, so helper scripts always run
    on the console-capable python.exe that sits next to it.
    """
    exe = sys.executable or 'python'
    if exe.lower().endswith('pythonw.exe'):
        alt = os.path.join(os.path.dirname(exe), 'python.exe')
        if os.path.isfile(alt):
            return alt
    return exe


def _run_once(cmd, cwd, timeout, env, input_bytes):
    kw = {}
    if os.name == 'nt':
        kw['creationflags'] = 0x08000000   # CREATE_NO_WINDOW: never flash a console
    r = subprocess.run(cmd, cwd=cwd, input=input_bytes,
                       stdin=(None if input_bytes is not None else subprocess.DEVNULL),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout, env=env, **kw)
    return (r.returncode, (r.stdout or b''), (r.stderr or b''))


def run_child(cmd, cwd=None, timeout=180, env=None, input_bytes=None):
    """Run a helper script and capture its output.

    Windows occasionally refuses a spawn: the child exits non-zero with completely empty
    stdout/stderr, which used to surface as a bare failure with no reason. A silent
    non-zero exit is retried twice before it is reported.
    """
    e = dict(os.environ if env is None else env)
    e['PYTHONIOENCODING'] = 'utf-8'
    e['PYTHONUTF8'] = '1'
    e['PYTHONUNBUFFERED'] = '1'
    for k in ('PYTHONHOME', 'PYTHONPATH'):
        e.pop(k, None)
    rc, ob, eb = 0, b'', b''
    for attempt in range(3):
        rc, ob, eb = _run_once(cmd, cwd, timeout, e, input_bytes)
        if rc == 0 or ob or eb or input_bytes is not None:
            return rc, ob, eb
        log('[WARN] child silent rc=%s attempt=%d cmd=%s' % (
            rc, attempt + 1, ' '.join(cmd)[:160]))
        time.sleep(0.25 * (attempt + 1))
    return rc, ob, eb



_REBUILD_GUARD = {'running': False, 'last': 0}


def _maybe_rebuild_index(max_age=6 * 3600):
    """Rebuild the read-only index when it is missing or older than max_age."""
    now = time.time()
    fresh = os.path.isfile(SEARCH_JSON) and (now - os.path.getmtime(SEARCH_JSON)) < max_age
    if fresh or _REBUILD_GUARD['running'] or (now - _REBUILD_GUARD['last']) < 300:
        return
    _REBUILD_GUARD['running'] = True
    _REBUILD_GUARD['last'] = now
    try:
        script = os.path.join(BASE, 'scripts', 'build_search_index.py')
        if os.path.isfile(script):
            subprocess.run([_child_python(), script, '--quiet'], timeout=180,
                           stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            log('search index rebuilt')
    except Exception as e:
        log('[WARN] rebuild index: %s' % str(e)[:120])
    finally:
        _REBUILD_GUARD['running'] = False



def build_cover(req):
    """Render a 2.35:1 cover with one of the ten templates (Pillow only)."""
    title = (req.get('title') or '').strip()
    if not title:
        raise RuntimeError(u'\u6807\u9898\u4e0d\u80fd\u4e3a\u7a7a')
    sub = (req.get('sub') or '').strip()
    tpl = (req.get('template') or 'A').strip().upper()
    if tpl not in ('A', 'B', 'C', 'D', 'E', 'F', 'G', 'H', 'I', 'J'):
        tpl = 'A'
    script = os.path.join(BASE, 'scripts', 'make_cover.py')
    outd = os.path.join(BASE, 'out', 'covers')
    os.makedirs(outd, exist_ok=True)
    cid = hashlib.md5((title + '|' + sub + '|' + tpl).encode('utf-8')).hexdigest()[:12]
    dst = os.path.join(outd, '%s.png' % cid)
    if os.path.isfile(dst):
        try:
            os.remove(dst)
        except Exception:
            pass
    cmd = [_child_python(), script, '--title', title, '--sub', sub,
           '--template', tpl, '--out', os.path.dirname(dst)]
    rc, ob, eb = run_child(cmd, timeout=120)
    if rc != 0:
        log('[WARN] cover rc=%s cmd=%s out=%s err=%s' % (
            rc, ' '.join(cmd)[-200:],
            ob.decode('utf-8', 'replace')[-300:].replace('\n', ' '),
            eb.decode('utf-8', 'replace')[-400:].replace('\n', ' ')))
        raise RuntimeError(eb.decode('utf-8', 'replace')[-200:] or ('cover rc=%s' % rc))
    made = ob.decode('utf-8', 'replace').strip().splitlines()
    if not made or not os.path.isfile(made[-1].strip()):
        raise RuntimeError(u'\u751f\u6210\u5931\u8d25')
    src = made[-1].strip()
    if os.path.abspath(src) != os.path.abspath(dst):
        shutil.move(src, dst)
    return {'url': '/out/covers/%s.png' % cid, 'template': tpl,
            'title': title, 'ts': time.strftime('%H:%M:%S')}


def build_ai_cover(req):
    """Generate a cover illustration with the local AI media proxy, then overlay text."""
    title = (req.get('title') or '').strip()
    if not title:
        raise RuntimeError(u'\u6807\u9898\u4e0d\u80fd\u4e3a\u7a7a')
    sub = (req.get('sub') or '').strip()
    acct = 'JXY' if (req.get('acct') or '') == 'JXY' else 'AHP'
    default_scene = 'journal' if acct == 'JXY' else 'robot'
    scene = (req.get('scene') or default_scene).strip()
    try:
        attempt = int(req.get('attempt') or 0)
    except Exception:
        attempt = 0
    script = os.path.join(BASE, 'scripts', 'make_ai_cover.py')
    outd = os.path.join(BASE, 'out', 'covers')
    os.makedirs(outd, exist_ok=True)
    seed = hashlib.md5((acct + '|' + title + '|' + sub + '|' + scene + '|' + str(attempt)).encode('utf-8')).hexdigest()[:12]
    dst = os.path.join(outd, 'ai_%s_%s_%d.png' % (acct.lower(), seed, attempt))
    if not os.path.isfile(dst):
        cmd = [_child_python(), script, '--title', title, '--sub', sub,
               '--acct', acct, '--scene', scene, '--attempt', str(attempt), '--out', outd]
        rc, ob, eb = run_child(cmd, timeout=300)
        if rc != 0:
            log('[WARN] ai cover rc=%s err=%s' % (rc, eb.decode('utf-8', 'replace')[-300:].replace('\n', ' ')))
            raise RuntimeError(eb.decode('utf-8', 'replace')[-300:] or ('ai cover rc=%s' % rc))
        made = ob.decode('utf-8', 'replace').strip().splitlines()
        src = made[-1].strip() if made else ''
        if not src or not os.path.isfile(src):
            raise RuntimeError(u'AI \u751f\u6210\u5931\u8d25')
        if os.path.abspath(src) != os.path.abspath(dst):
            shutil.move(src, dst)
    return {'url': '/out/covers/%s' % os.path.basename(dst), 'scene': scene,
            'acct': acct, 'attempt': attempt, 'title': title, 'ts': time.strftime('%H:%M:%S')}


def search_items(q, limit=30):
    """Substring search over the read-only index built by scripts/build_search_index.py."""
    q = (q or '').strip()
    if not q:
        return {'items': [], 'count': 0, 'updatedAt': None}
    _maybe_rebuild_index()
    if not os.path.isfile(SEARCH_JSON):
        return {'items': [], 'count': 0, 'updatedAt': None, 'needBuild': True}
    mt = os.path.getmtime(SEARCH_JSON)
    if _SEARCH_CACHE['data'] is None or _SEARCH_CACHE['mtime'] != mt:
        try:
            with io.open(SEARCH_JSON, encoding='utf-8') as f:
                _SEARCH_CACHE['data'] = json.load(f)
            _SEARCH_CACHE['mtime'] = mt
        except Exception:
            return {'items': [], 'count': 0, 'updatedAt': None}
    data = _SEARCH_CACHE['data'] or {}
    ql = q.lower()
    hits = []
    for it in data.get('items') or []:
        title = (it.get('t') or '')
        tl = title.lower()
        if ql not in tl:
            snip = (it.get('s') or '')
            if ql not in snip.lower():
                continue
        score = 0
        if tl == ql:
            score += 12
        if tl.startswith(ql):
            score += 6
        if ql in tl:
            score += 4
        if ql in (it.get('s') or '').lower():
            score += 1
        score += {'post': 2, 'topic': 2, 'draft': 3, 'conclusion': 1}.get(it.get('k'), 0)
        hits.append((score, it.get('d') or '', it))
    hits.sort(key=lambda x: (x[0], x[1]), reverse=True)
    items = []
    for score, day, it in hits[:limit]:
        items.append({'t': it.get('t'), 'k': it.get('k'), 'acc': it.get('acc'),
                      'pf': it.get('pf'), 'd': it.get('d'), 'v': it.get('v'),
                      'u': it.get('u'), 'p': it.get('p'), 's': it.get('s'),
                      'tag': it.get('tag')})
    return {'items': items, 'count': len(hits), 'updatedAt': data.get('updatedAt')}


def _topic_filter(ns, items, limit=8):
    """No more 'seen once, hidden forever'. Keep every item so the page can show
    the whole pool grouped by tag; the refresh button only pulls new rows."""
    store = _seen_topics_load()
    seen = store.get(ns) or {}
    today = datetime.date.today().isoformat()
    for x in items:
        k = _topic_key(x)
        if k and k not in seen:
            seen[k] = today
    store[ns] = seen
    _seen_topics_save(store)
    cap = len(items) if (limit is None or limit <= 0) else limit
    return items[:cap], False


TAG_RULES = None


def _tag_rules():
    global TAG_RULES
    if TAG_RULES is None:
        fp = os.path.join(os.path.dirname(BASE), 'ql-dashboard', 'scripts', 'topics.json')
        try:
            with io.open(fp, encoding='utf-8') as f:
                TAG_RULES = json.load(f)
        except Exception:
            TAG_RULES = {}
    return TAG_RULES


def _tag_of(title):
    t = (title or '').lower()
    rules = _tag_rules()
    best, score_best = '', 0
    for name, kws in rules.items():
        sc = sum(len(k) for k in kws if k.lower() in t)
        if sc >= score_best and sc > 0:
            best, score_best = name, sc
    return best or u'\u5176\u4ed6'


def _tag_groups(items):
    """Group items by topic tag, biggest engagement first."""
    buckets = {}
    for it in items:
        tag = it.get('tag') or _tag_of(it.get('t'))
        it['tag'] = tag
        buckets.setdefault(tag, []).append(it)
    rows = []
    for tag, arr in buckets.items():
        arr.sort(key=lambda x: -((x.get('l') or 0) + (x.get('col') or 0)))
        rows.append({'tag': tag, 'count': len(arr), 'items': arr})
    rows.sort(key=lambda r: (r['tag'] == u'\u5176\u4ed6', -r['count']))
    return rows


def _groups_with_today(items, flag='today'):
    """今日新增单独成组放最前，避免被标签分组和互动排序打散。"""
    today = [x for x in items if x.get(flag)]
    rest = [x for x in items if not x.get(flag)]
    out = []
    if today:
        out.append({'tag': u'今日新增', 'count': len(today), 'items': today})
    out.extend(_tag_groups(rest))
    return out


_DEADLINE_RE = __import__('re').compile(
    u'(?:\u622a\u6b62|\u62a5\u540d\u81f3|\u622a\u81f3|\u622a\u6b62\u65e5\u671f|\u81f3)\\s*'
    u'(20\\d{2})[-/\u5e74]?(\\d{1,2})[-/\u6708](\\d{1,2})')


def _is_expired(text, today):
    """True when the text states a deadline that is already behind us."""
    t = text or ''
    if u'已截止' in t or u'已结束' in t:
        return True
    for m in _DEADLINE_RE.finditer(t):
        try:
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if datetime.date(y, mo, d) < today:
                return True
        except Exception:
            continue
    return False


def _drop_stale_cands(cols):
    """Drop candidates whose stated deadline already passed or that have no content."""
    today = datetime.date.today()
    out = []
    for c in cols or []:
        keep = []
        for k in (c.get('cands') or []):
            blob = ' '.join(str(k.get(x) or '') for x in ('t', 'st'))
            if not (k.get('t') or '').strip():
                continue
            if _is_expired(blob, today):
                continue
            keep.append(k)
        if keep:
            c2 = dict(c)
            c2['cands'] = keep
            out.append(c2)
    return out


def _topic_filter_cols(cols, min_per_col=1):
    store = _seen_topics_load()
    seen = store.get('gzh') or {}
    out = []
    for c in cols or []:
        cands = c.get('cands') or []
        keep = [k for k in cands if _topic_key(k) and _topic_key(k) not in seen]
        if cands and len(keep) < min_per_col:
            out.append(c)
            continue
        nc = dict(c)
        nc['cands'] = keep
        out.append(nc)
    for c in out:
        for k in c.get('cands') or []:
            kk = _topic_key(k)
            if kk:
                seen[kk] = datetime.date.today().isoformat()
    store['gzh'] = seen
    _seen_topics_save(store)
    return out


def clean_cover(v):
    """飞书首图字段可能是 "url" / "[url]" / "url,url2"，统一取第一个 http 地址。"""
    t = (v or '').strip()
    if not t:
        return ''
    m = re.findall(r'https?://[^\s\]\[,"\']+', t)
    if not m:
        return ''
    u = m[0].rstrip(')').rstrip(']')
    if u.startswith('http://'):
        u = 'https://' + u[7:]
    return u


def clean_borrow_text(t):
    """把小红书正文清成可直接改写的文案：去话题标签、@、营销尾巴、压缩空行。"""
    import re as _re
    t = t or ''
    t = t.replace(u'\u200b', '').replace('\r\n', '\n').replace('\r', '\n')
    t = _re.sub(u'#[^\\s#]{1,30}', '', t)
    t = _re.sub(u'@[\\w\\u4e00-\\u9fa5_-]{1,20}', '', t)
    t = _re.sub(u'【[^】]{0,20}(广告|推广|合作)[^】]{0,10}】', '', t)
    t = _re.sub(u'(展开全文|收起|全文|点击查看|查看图片)', '', t)
    lines = []
    for ln in t.split('\n'):
        ln = ln.strip()
        if not ln:
            if lines and lines[-1] != '':
                lines.append('')
            continue
        lines.append(ln)
    out = '\n'.join(lines).strip()
    out = _re.sub(u'\n{3,}', '\n\n', out)
    return out


def topic_borrow(req):
    """返回某个选题的封面 + 可借鉴文案。优先飞书「正文内容」，找不到就抓原链接。"""
    url = (req.get('url') or '').strip()
    title = (req.get('title') or '').strip()
    import json as _json
    import glob as _glob
    import re as _re
    dumps = sorted(_glob.glob(os.path.join(tempfile.gettempdir(), 'nmc_feishu_*.ndjson')))
    if not dumps:
        raise RuntimeError(u'\u98de\u4e66\u6570\u636e\u6ca1\u6709\u7f13\u5b58\uff0c\u5148\u5237\u65b0\u4e00\u6b21\u9009\u9898')

    def _nid(u):
        m = _re.search(r'/explore/([0-9a-zA-Z]+)', u or '')
        return m.group(1) if m else (u or '').split('?')[0].rstrip('/')

    def _rows():
        for fp in dumps:
            try:
                fh = io.open(fp, encoding='utf-8')
            except Exception:
                continue
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield _json.loads(line)
                except Exception:
                    continue
            fh.close()

    want = _nid(url)
    hit = None
    for r in _rows():
        lu = clean_url(r.get(u'\u7b14\u8bb0\u94fe\u63a5')) or ''
        ti = (r.get(u'\u6807\u9898') or '').strip()
        if want and lu and (want in lu or _nid(lu) == want):
            hit = r
            break
        if title and ti == title:
            hit = r
            break
    if hit is None and title:
        for r in _rows():
            if (r.get(u'\u6807\u9898') or '').strip().startswith(title[:12]):
                hit = r
                break
    if hit is None:
        if url:
            try:
                raw2 = fetch_url_text(url) or ''
            except Exception:
                raw2 = ''
            if raw2 and len(raw2) > 40 and u'\u4f60\u8bbf\u95ee\u7684\u9875\u9762\u4e0d\u89c1\u4e86' not in raw2:
                t2 = clean_borrow_text(raw2)
                return {'title': title, 'author': '', 'cover': '', 'text': t2,
                        'chars': len(t2), 'source': 'fetch_url', 'url': url}
        raise RuntimeError(u'\u98de\u4e66\u91cc\u6ca1\u627e\u5230\u8fd9\u6761\uff0c\u94fe\u63a5\u4e5f\u6293\u4e0d\u5230\u6b63\u6587\uff0c\u8bf7\u70b9\u9898\u76ee\u65c1\u8fb9\u7684\u94fe\u63a5\u624b\u52a8\u590d\u5236')

    cover = clean_cover(hit.get(u'\u89c6\u9891\u94fe\u63a5/\u9996\u56fe\u94fe\u63a5'))
    raw = (hit.get(u'\u6b63\u6587\u5185\u5bb9') or '').strip()
    txt = clean_borrow_text(raw)
    return {
        'title': (hit.get(u'\u6807\u9898') or '').strip(),
        'author': hit.get(u'\u535a\u4e3b\u540d\u79f0') or '',
        'cover': cover, 'text': txt, 'chars': len(txt),
        'source': ('feishu_body' if raw else 'empty'),
        'url': clean_url(hit.get(u'\u7b14\u8bb0\u94fe\u63a5')) or url,
    }


# ---- Borrow: download every image of a note -> OCR -> proofread + paragraph ----------
# Workflow is fixed by product spec: images in, corrected & merged prose out.
# Prompts and user-facing strings live in data/borrow_prompts.json so this file stays ASCII.
BORROW_DIR = os.path.join(BASE, 'data', 'borrow')
BORROW_PROMPTS = os.path.join(BASE, 'data', 'borrow_prompts.json')
BORROW_JOBS = {}


def _borrow_cfg():
    try:
        with io.open(BORROW_PROMPTS, encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _bmsg(key, default=''):
    v = (_borrow_cfg().get('msgs') or {}).get(key)
    return v if v else default


def _borrow_ua():
    return ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
            '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36')


def _borrow_browser_images(url):
    """Logged-in XHS session opens the note page; __INITIAL_STATE__ holds the full imageList."""
    script = os.path.join(YXER_DIR, 'xhs_note_images.js')
    if not os.path.isfile(script):
        return {'ok': False, 'error': 'missing script xhs_note_images.js'}
    try:
        accs = _xhs_accounts()
    except Exception:
        accs = []
    if not accs:
        return {'ok': False, 'error': 'no xhs account available'}
    last = {'ok': False, 'error': 'not tried'}
    for a in accs[:2]:
        try:
            r = subprocess.run([_node_exe(), script, a.get('id'), url], cwd=YXER_DIR,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=240,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            lines = [x for x in (r.stdout or b'').decode('utf-8', 'replace').splitlines()
                     if x.strip().startswith('{')]
            if not lines:
                last = {'ok': False, 'error': 'script no output'}
                continue
            d = json.loads(lines[-1])
            if d.get('ok'):
                d['via'] = 'browser'
                return d
            last = d
        except Exception as e:
            last = {'ok': False, 'error': str(e)[:140]}
    return last


def _borrow_html_images(url, limit=18):
    """Last-resort fallback for non-XHS links: pull <img> from the raw HTML."""
    try:
        req = urllib.request.Request(url, headers={'User-Agent': _borrow_ua(), 'Referer': url})
        html = urllib.request.urlopen(req, timeout=30).read().decode('utf-8', 'replace')
    except Exception as e:
        return {'ok': False, 'error': str(e)[:140]}
    import re as _re
    import urllib.parse as _up
    cands = _re.findall(r'<img[^>]+?(?:data-src|data-original|src)=["\']([^"\']+)["\']', html, _re.I)
    cands += _re.findall(r'content=["\'](https?://[^"\']+\.(?:jpg|jpeg|png|webp))["\']', html, _re.I)
    out = []
    for c in cands:
        u = _up.urljoin(url, c.strip())
        if not u.startswith('http'):
            continue
        lu = u.lower()
        if any(x in lu for x in ('icon', 'logo', 'avatar', 'sprite', 'spacer', '/blank', '1x1')):
            continue
        if u not in out:
            out.append(u)
    tit = ''
    m = _re.search(r'<title[^>]*>(.*?)</title>', html, _re.S | _re.I)
    if m:
        tit = _re.sub(r'\s+', ' ', m.group(1)).strip()
    return {'ok': bool(out), 'images': out[:limit], 'title': tit, 'desc': '', 'author': '',
            'via': 'html', 'error': '' if out else 'no img tag found'}


def _borrow_collect(url):
    """Resolve every image of the target link: signed API -> logged-in browser -> raw HTML."""
    if not url:
        return {'ok': False, 'error': _bmsg('noUrl', 'missing url')}
    errs = []
    if ('xiaohongshu.com' in url) or ('xhslink.com' in url):
        try:
            api = xhs_api_note(url)
        except Exception as e:
            api = {'ok': False, 'error': str(e)[:100]}
        if api.get('ok') and (api.get('images') or []):
            return {'ok': True, 'images': api['images'][:28], 'title': (api.get('title') or '').strip(),
                    'desc': api.get('desc') or '', 'author': '', 'via': 'api', 'error': ''}
        errs.append('api: ' + str(api.get('error') or '')[:70])
        b = _borrow_browser_images(url)
        if b.get('ok'):
            return {'ok': True, 'images': (b.get('images') or [])[:28],
                    'title': (b.get('title') or '').strip(), 'desc': b.get('desc') or '',
                    'author': b.get('author') or '', 'via': b.get('via') or 'browser', 'error': ''}
        errs.append('browser: ' + str(b.get('error') or '')[:70])
    g = _borrow_html_images(url)
    if g.get('ok'):
        return {'ok': True, 'images': g['images'], 'title': (g.get('title') or '').strip(),
                'desc': '', 'author': '', 'via': 'html', 'error': ''}
    errs.append('html: ' + str(g.get('error') or '')[:70])
    return {'ok': False, 'error': _bmsg('noImages', 'no image found') + ' (' + ' / '.join(errs) + ')'}


def _borrow_dl(url, folder, idx):
    ref = 'https://www.xiaohongshu.com/' if ('xhscdn' in url or 'xiaohongshu' in url) else url
    try:
        req = urllib.request.Request(url, headers={'User-Agent': _borrow_ua(), 'Referer': ref})
        data = urllib.request.urlopen(req, timeout=90).read()
    except Exception:
        return ''
    if len(data) < 3000:
        return ''
    ext = '.jpg'
    if data[:4] == b'RIFF':
        ext = '.webp'
    elif data[:4] == b'\x89PNG':
        ext = '.png'
    elif data[:6] in (b'GIF87a', b'GIF89a'):
        ext = '.gif'
    try:
        if not os.path.isdir(folder):
            os.makedirs(folder)
        fp = os.path.join(folder, '%02d%s' % (idx, ext))
        with open(fp, 'wb') as f:
            f.write(data)
        return fp
    except Exception:
        return ''


def _borrow_thumb(fp, px=360):
    try:
        from PIL import Image
        im = Image.open(fp).convert('RGB')
        im.thumbnail((px, px))
        buf = io.BytesIO()
        im.save(buf, 'JPEG', quality=74)
        return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')
    except Exception:
        return ''


BORROW_VISION_IDS = ('kimi-k3.1-pro', 'mimo-v2.6-pro', 'kimi-k2.8-preview',
                     'minimax-m3.1-flash', 'hy4flash')


def _borrow_vision(prompt, image_path, maxtok=2000):
    """OCR with a non-thinking vision model first.

    hy4flash / hy4std are reasoning models: with a 1500-token budget the whole
    completion is eaten by reasoning_content and `content` comes back empty.
    Kimi / mimo answer directly and keep {{placeholders}} verbatim.
    """
    if not prompt or not os.path.isfile(image_path):
        return ''
    send, tmp = image_path, ''
    try:
        from PIL import Image
        im = Image.open(image_path).convert('RGB')
        im.thumbnail((1000, 1000))
        t = tempfile.NamedTemporaryFile(suffix='.jpg', delete=False)
        tmp = t.name
        t.close()
        im.save(tmp, quality=82)
        send = tmp
    except Exception:
        pass
    try:
        with open(send, 'rb') as f:
            b64 = base64.b64encode(f.read()).decode('ascii')
    except Exception:
        return ''
    finally:
        if tmp:
            try:
                os.remove(tmp)
            except Exception:
                pass
    try:
        with io.open(CFG['gzh']['modelsFile'], encoding='utf-8') as f:
            models = json.load(f)
    except Exception:
        models = []
    by_id = {x.get('id'): x for x in models}
    tries = [by_id[i] for i in BORROW_VISION_IDS if i in by_id]
    if not tries:
        tries = [x for x in models if x.get('supportsImages')][:3]
    for m in tries:
        payload = {'model': m.get('id'), 'messages': [{'role': 'user', 'content': [
            {'type': 'text', 'text': prompt},
            {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + b64, 'detail': 'high'}}]}],
            'max_tokens': maxtok, 'stream': False}
        try:
            req = urllib.request.Request(
                m['url'], data=json.dumps(payload).encode('utf-8'),
                headers={'Content-Type': 'application/json',
                         'Authorization': 'Bearer ' + str(m.get('apiKey', ''))})
            j = json.loads(urllib.request.urlopen(req, timeout=240).read().decode('utf-8', 'replace'))
            txt = (j['choices'][0]['message'].get('content') or '').strip()
            if len(txt) >= 2:
                return txt
        except Exception:
            continue
    return ''


def _borrow_ocr(fp):
    p = _borrow_cfg().get('ocrPrompt') or ''
    if not p:
        return ''
    return (_borrow_vision(p, fp, maxtok=2200) or '').strip()


def _borrow_strip_markup(t):
    """Remove page markers / title hints the model may echo back into its answer."""
    import re as _re
    s = t or ''
    s = _re.sub(r'\[note title\][^\n]*', '', s)
    s = _re.sub(r'\[p\d+\]', '', s)
    s = _re.sub(r'^[ \t]*-{3,}[ \t]*$', '', s, flags=_re.M)
    s = _re.sub(r'[ \t]+\n', '\n', s)
    s = _re.sub(r'\n{3,}', '\n\n', s)
    return s.strip()


def _borrow_merge_lines(t):
    """Deterministic paragraph fallback: glue hard-wrapped lines, keep numbered lists."""
    import re as _re
    if not t:
        return t
    list_re = _re.compile(r'^\s*(?:\d+[.、)）]|[①-⑳]|[-•·*])\s*')
    end_re = _re.compile(r'[。！？!?；;：:…」』）)]$')
    out = []
    for line in [x.strip() for x in t.split('\n')]:
        if not line:
            if out and out[-1] != '':
                out.append('')
            continue
        prev = out[-1] if out else ''
        if (prev and prev != '' and not list_re.match(line) and not list_re.match(prev)
                and not end_re.search(prev)):
            out[-1] = prev + line
        else:
            out.append(line)
    txt = '\n'.join(out)
    txt = _re.sub(r'\n{3,}', '\n\n', txt).strip()
    return txt


def _borrow_polish(pages, title):
    """Ask the text model to fix typos/punctuation/wording only, then merge into paragraphs."""
    cfg = _borrow_cfg()
    tpl = cfg.get('polishPrompt') or ''
    mark = _bmsg('noTextMark', 'no text')
    blocks = []
    for p in pages:
        raw = (p.get('raw') or '').strip()
        if raw and raw != mark:
            blocks.append(raw)
    ocr = '\n---\n'.join(blocks)
    if not tpl:
        return _borrow_merge_lines(ocr), [], []
    prompt = tpl.replace('{N}', str(len(blocks))).replace('{OCR}', ocr)
    if title:
        prompt += '\n\n' + _bmsg('titleHint', '').replace('{T}', str(title))
    try:
        out = call_llm(prompt, maxtok=3200, temperature=0.2)
    except Exception as e:
        return _borrow_merge_lines(ocr), [], ['polish failed: ' + str(e)[:120]]
    txt, fixes, dropped = '', [], []
    try:
        j = _json_loose(out)
        txt = str(j.get('text') or '').strip()
        if isinstance(j.get('fixes'), list):
            fixes = j['fixes']
        if isinstance(j.get('dropped'), list):
            dropped = j['dropped']
    except Exception:
        txt = (out or '').strip()
    txt = _borrow_strip_markup(txt)
    if not txt:
        txt = _borrow_merge_lines(ocr)
    return txt, fixes[:12], dropped[:6]


def _borrow_worker(job_id, req):
    job = BORROW_JOBS.get(job_id) or {}
    mark = _bmsg('noTextMark', 'no text')

    def upd(**kw):
        job.update(kw)
        BORROW_JOBS[job_id] = job

    t0 = time.time()
    try:
        url = str(req.get('url') or '').strip()
        upd(stage=_bmsg('stageFind', 'opening link'), progress=5)
        got = _borrow_collect(url)
        if not got.get('ok'):
            raise RuntimeError(got.get('error') or _bmsg('noImages', 'no image'))
        imgs = [u for u in (got.get('images') or []) if str(u).startswith('http')][:18]
        if not imgs:
            raise RuntimeError(_bmsg('noImages', 'no image'))
        folder = os.path.join(BORROW_DIR, job_id)
        n = len(imgs)
        upd(title=got.get('title') or '', author=got.get('author') or '',
            desc=got.get('desc') or '', via=got.get('via') or '', total=n)
        pages, files = [], []
        for i, u in enumerate(imgs):
            if time.time() - t0 > 900:
                raise RuntimeError('timeout after 900s')
            i0 = i + 1
            upd(stage=_bmsg('stageDownload', 'downloading').replace('{i}', str(i0)).replace('{n}', str(n)),
                progress=8 + int(66.0 * i / n))
            fp = _borrow_dl(u, folder, i0)
            files.append(fp or '')
            raw = ''
            if fp:
                upd(stage=_bmsg('stageOcr', 'reading').replace('{i}', str(i0)).replace('{n}', str(n)),
                    progress=10 + int(70.0 * i / n))
                try:
                    raw = _borrow_ocr(fp)
                except Exception:
                    raw = ''
            pages.append({'i': i0, 'img': '/api/borrow/img?job=%s&i=%d' % (job_id, i0),
                          'thumb': _borrow_thumb(fp) if fp else '', 'raw': raw, 'ok': bool(fp)})
            upd(pages=list(pages), files=list(files))
        readable = [p for p in pages if (p.get('raw') or '').strip() and p['raw'].strip() != mark]
        if not readable:
            raise RuntimeError(_bmsg('noText', 'no text found'))
        upd(stage=_bmsg('stagePolish', 'proofreading'), progress=88)
        text, fixes, dropped = _borrow_polish(readable, got.get('title') or '')
        raw_all = '\n\n'.join('[p%d]\n%s' % (p['i'], p['raw']) for p in readable)
        upd(status='done', progress=100, stage=_bmsg('stageDone', 'done'),
            text=text, fixes=fixes, dropped=dropped, raw=raw_all,
            stats={'images': n, 'pages': len(readable),
                   'ocrChars': sum(len(p['raw']) for p in readable),
                   'chars': len(text), 'seconds': round(time.time() - t0, 1)})
    except Exception as e:
        upd(status='failed', error=str(e)[:260], progress=100)


def borrow_album_start(req):
    url = str((req or {}).get('url') or '').strip()
    if not url:
        return {'ok': False, 'error': _bmsg('noUrl', 'missing url')}
    for k, v in list(BORROW_JOBS.items()):
        if v.get('url') == url and v.get('status') == 'running' and (time.time() - (v.get('at') or 0)) < 900:
            return {'ok': True, 'jobId': k, 'status': 'running', 'reused': True}
    if len(BORROW_JOBS) > 20:
        for k in sorted(BORROW_JOBS.keys(), key=lambda x: BORROW_JOBS[x].get('at') or 0)[:10]:
            BORROW_JOBS.pop(k, None)
    # Downloaded pages pile up fast (18 images per note); keep a week of them only.
    try:
        now = time.time()
        if os.path.isdir(BORROW_DIR):
            for name in os.listdir(BORROW_DIR):
                d = os.path.join(BORROW_DIR, name)
                if os.path.isdir(d) and now - os.path.getmtime(d) > 7 * 86400:
                    import shutil as _sh
                    _sh.rmtree(d, ignore_errors=True)
    except Exception:
        pass
    job_id = 'br%x' % int(time.time() * 1000)
    BORROW_JOBS[job_id] = {'id': job_id, 'url': url, 'title': (req or {}).get('title') or '',
                           'status': 'running', 'stage': '', 'progress': 1, 'at': time.time(),
                           'pages': [], 'text': '', 'error': '', 'files': []}
    threading.Thread(target=_borrow_worker, args=(job_id, dict(req or {})), daemon=True).start()
    return {'ok': True, 'jobId': job_id, 'status': 'running'}


def borrow_album_status(job_id):
    j = BORROW_JOBS.get(job_id)
    if not j:
        return {'ok': False, 'error': _bmsg('jobLost', 'job expired')}
    d = {k: v for k, v in j.items() if k != 'files'}
    d['ok'] = True
    d['jobId'] = job_id
    return d


# ---- Rewrite: pasted wechat article -> de-dup rewrite -> all-inline wechat html ------
# The model only produces text blocks; every style attribute is emitted here so the
# pasted result keeps formatting inside the WeChat editor (no <style>, no class).
REWRITE_PROMPTS = os.path.join(BASE, 'data', 'rewrite_prompts.json')
REWRITE_JOBS = {}

RW_PALETTES = {
    'blue': {'name': '\u4eae\u84dd', 'main': '#2563EB', 'note': '#EAF3FF',
             'end': '#F7F9FC', 'bar': '#8FB6E8'},
    'orange': {'name': '\u7425\u73c0\u6a59', 'main': '#D97706', 'note': '#FDF3E3',
               'end': '#FBF8F3', 'bar': '#EFC389'},
    'violet': {'name': '\u7d2b\u85e4', 'main': '#7C5CD6', 'note': '#F1EDFC',
               'end': '#F8F7FB', 'bar': '#C0AEEC'},
    'berry': {'name': '\u8393\u7ea2', 'main': '#C2417B', 'note': '#FBEAF2',
              'end': '#FAF6F8', 'bar': '#E39EC1'},
}

RW_CONTAINER = ('max-width:680px;margin:0 auto;padding:24px 16px;'
                "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;"
                'font-size:15px;line-height:1.75;color:#626262;')

RW_IMG_TAG = '@@IMG%s@@'


def _rw_cfg():
    try:
        with io.open(REWRITE_PROMPTS, encoding='utf-8') as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _rw_msg(key, default=''):
    v = (_rw_cfg().get('msgs') or {}).get(key)
    return v if v else default


def _rw_esc(s):
    s = '' if s is None else str(s)
    return (s.replace('&', '&amp;').replace('<', '&lt;')
             .replace('>', '&gt;').replace('"', '&quot;'))


def _rw_inline(s, color):
    """Escape a text run, then turn **...** into the highlight strong tag."""
    t = _rw_esc(s)
    t = re.sub(r'\*\*(.+?)\*\*', r'<strong style="color:%s;font-weight:800;">\1</strong>' % color, t)
    t = t.replace('**', '')
    return t


def _rw_is_image_url(u):
    ul = u.lower()
    if re.search(r'(qpic\.cn|qlogo\.cn|mmbiz\.qpic|wx_fmt=|/mmbiz_)', ul):
        return True
    return bool(re.search(r'\.(png|jpe?g|gif|webp|bmp)(\?|#|$)', ul))


def _rw_mask_images(text):
    """Lift every image url out of the prose and leave a stable placeholder."""
    out, imgs = [], []
    pos = 0
    for m in re.finditer(r'https?://[^\s<>"\'\u3000]+', text):
        u = m.group(0)
        u = u.rstrip('\uff0c\u3002\uff1b\uff1a\uff09\uff3d\uff01\uff1f,.;:)]}\u300b')
        if not _rw_is_image_url(u):
            continue
        out.append(text[pos:m.start()])
        imgs.append(u)
        out.append(' ' + (RW_IMG_TAG % len(imgs)) + ' ')
        pos = m.start() + len(u)
    out.append(text[pos:])
    return ''.join(out), imgs


def _rw_is_article_url(s):
    s = (s or '').strip()
    if len(s) > 400 or ' ' in s or '\n' in s:
        return False
    return bool(re.match(r'https?://(?:mp\.weixin\.qq\.com|weixin\.qq\.com)/', s))


def _rw_find_tables(seg):
    """Return [(start, end)] spans of top-level <table>...</table> blocks."""
    spans, low, pos = [], seg.lower(), 0
    while True:
        a = low.find('<table', pos)
        if a < 0:
            break
        depth, i, end = 0, a, -1
        while i < len(seg):
            na = low.find('<table', i)
            nb = low.find('</table>', i)
            if nb < 0:
                break
            if 0 <= na < nb:
                depth += 1
                i = na + 6
            else:
                depth -= 1
                i = nb + 8
                if depth == 0:
                    end = i
                    break
        if end < 0:
            break
        spans.append((a, end))
        pos = end
    return spans


class _RWTableParse(HTMLParser):
    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.rows = []
        self.cur_row = None
        self.cur_cell = None
        self.skip = 0

    def _flush_cell(self):
        c = self.cur_cell
        if c is None:
            return
        if self.cur_row is None:
            self.cur_row = []
        txt = ''.join(c['buf']).replace('\u00a0', ' ')
        txt = re.sub(r'[ \t\u3000]+', ' ', txt)
        txt = '\n'.join(x.strip() for x in txt.split('\n') if x.strip())
        self.cur_row.append({'t': txt[:800], 'cs': c['cs'], 'rs': c['rs'], 'th': c['th']})
        self.cur_cell = None

    def handle_starttag(self, tag, attrs):
        t = (tag or '').lower()
        if t in ('script', 'style', 'noscript'):
            self.skip += 1
            return
        if self.skip:
            return
        a = dict(attrs)
        if t == 'tr':
            self._flush_cell()
            self.cur_row = []
            return
        if t in ('td', 'th'):
            self._flush_cell()
            if self.cur_row is None:
                self.cur_row = []
            try:
                cs = max(1, min(8, int(a.get('colspan') or 1)))
            except Exception:
                cs = 1
            try:
                rs = max(1, min(40, int(a.get('rowspan') or 1)))
            except Exception:
                rs = 1
            self.cur_cell = {'buf': [], 'cs': cs, 'rs': rs, 'th': t == 'th'}
            return
        if self.cur_cell is not None:
            if t == 'br':
                self.cur_cell['buf'].append('\n')
            elif t in ('p', 'div', 'section', 'li'):
                self.cur_cell['buf'].append('\n')

    def handle_startendtag(self, tag, attrs):
        if (tag or '').lower() == 'br' and self.cur_cell is not None:
            self.cur_cell['buf'].append('\n')

    def handle_endtag(self, tag):
        t = (tag or '').lower()
        if t in ('script', 'style', 'noscript'):
            if self.skip:
                self.skip -= 1
            return
        if self.skip:
            return
        if t in ('td', 'th'):
            self._flush_cell()
            return
        if t == 'tr':
            self._flush_cell()
            if self.cur_row is not None:
                self.rows.append(self.cur_row)
            self.cur_row = None

    def handle_data(self, data):
        if not self.skip and self.cur_cell is not None and data:
            self.cur_cell['buf'].append(data)


def _rw_parse_table(html):
    """Parse one data table; None when it is empty or a 1-column layout wrapper."""
    p = _RWTableParse()
    try:
        p.feed(html)
        p.close()
    except Exception:
        pass
    p._flush_cell()
    if p.cur_row is not None:
        p.rows.append(p.cur_row)
    rows = [r for r in p.rows if r and any((c.get('t') or '').strip() for c in r)]
    if len(rows) < 2:
        return None
    widest = max(sum(int(c.get('cs') or 1) for c in r) for r in rows)
    if widest < 2:
        return None
    head = any(c.get('th') for c in rows[0])
    return {'head': head, 'rows': rows}


class _RWHtmlText(HTMLParser):
    """Wechat body html -> plain text, with every image url kept as its own line.

    A regex pass is not enough: wechat inline styles are longer than any sane tag
    length cap, so leftover style fragments leak into the model input and come back
    as escaped garbage in the article.
    """
    BLOCK = ('p', 'div', 'section', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
             'blockquote', 'tr', 'figure', 'figcaption', 'table', 'ul', 'ol')

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.out = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        t = (tag or '').lower()
        if t in ('script', 'style', 'noscript'):
            self.skip += 1
            return
        if t == 'img':
            a = dict(attrs)
            u = (a.get('data-src') or a.get('src') or '').strip()
            if u.lower().startswith('http'):
                self.out.append('\n' + u + '\n')
            return
        if t == 'br':
            self.out.append('\n')
            return
        if t in self.BLOCK:
            self.out.append('\n')

    def handle_endtag(self, tag):
        t = (tag or '').lower()
        if t in ('script', 'style', 'noscript'):
            if self.skip:
                self.skip -= 1
            return
        if t in self.BLOCK:
            self.out.append('\n')

    def handle_data(self, data):
        if self.skip or not data:
            return
        self.out.append(data)

    def text(self):
        s = ''.join(self.out).replace('\u00a0', ' ')
        lines = [re.sub(r'[ \t\u3000]+', ' ', ln).strip() for ln in s.split('\n')]
        return '\n'.join([ln for ln in lines if ln])


def _rw_strip_html(seg):
    p = _RWHtmlText()
    try:
        p.feed(seg)
        p.close()
    except Exception:
        pass
    return p.text()


def _rw_fetch_article(url):
    """Fetch a wechat article: returns (title, body_text, tables)."""
    req = urllib.request.Request(url.strip(), headers={
        'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                       '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'),
        'Accept-Language': 'zh-CN,zh;q=0.9',
    })
    raw = urllib.request.urlopen(req, timeout=30).read()
    h = raw.decode('utf-8', 'replace')
    title = ''
    m = re.search(r'<meta\s+property="og:title"\s+content="([^"]*)"', h)
    if not m:
        m = re.search(r'<h1[^>]*id="activity-name"[^>]*>(.*?)</h1>', h, re.S)
    if m:
        title = re.sub(r'<[^>]+>', '', m.group(1))
        title = htmlmod.unescape(title).replace('\u00a0', ' ').strip()
    i = h.find('id="js_content"')
    if i < 0:
        raise RuntimeError(_rw_msg('noBody', 'article body not found'))
    gt = h.find('>', i)
    seg = h[(gt + 1) if gt > 0 else i:i + 900000]
    for cut in ('rich_media_tool', 'js_pc_qr_code', 'rich_media_area_extra'):
        j = seg.find(cut)
        if j > 0:
            seg = seg[:j]
            break
    # Data tables are lifted out before text flattening: the model never touches them,
    # they are re-inserted at the exact same spot as a real <table> in the output.
    tables, parts, last = [], [], 0
    for a, b in _rw_find_tables(seg):
        tb = _rw_parse_table(seg[a:b])
        if not tb:
            continue
        parts.append(seg[last:a])
        parts.append('\n\n@@TABLE%d@@\n\n' % len(tables))
        tables.append(tb)
        last = b
    if tables:
        parts.append(seg[last:])
        seg = ''.join(parts)
    body = _rw_strip_html(seg)
    if len(body) < 40:
        raise RuntimeError(_rw_msg('noBody', 'article body not found'))
    return title, body, tables


def _rw_clean_text(t):
    s = t or ''
    s = s.replace('\r\n', '\n').replace('\r', '\n').replace('\u00a0', ' ')
    s = re.sub(r'<br\s*/?>', '\n', s, flags=re.I)
    s = re.sub(r'</(p|div|section|h[1-6]|li|tr)>', '\n', s, flags=re.I)
    s = re.sub(r'<[^>]{1,400}>', '', s)
    s = s.replace('&nbsp;', ' ').replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>')
    s = re.sub(r'[ \t\u3000]+', ' ', s)
    s = re.sub(r'\n{3,}', '\n\n', s)
    return s.strip()


def _rw_paras(t):
    """One non-empty line = one paragraph (this is how a wechat article copies out)."""
    return [x.strip() for x in (t or '').split('\n') if x.strip()]


def _rw_chunks(t, limit=1300):
    """Split at paragraph boundaries so each chunk stays inside a comfortable token budget."""
    paras = [p for p in re.split(r'\n{2,}', t) if p.strip()]
    if len(paras) <= 1:
        paras = [p for p in t.split('\n') if p.strip()]
    chunks, cur = [], ''
    for p in paras:
        if cur and len(cur) + len(p) > limit:
            chunks.append(cur.strip())
            cur = p
        else:
            cur = (cur + '\n\n' + p) if cur else p
    if cur.strip():
        chunks.append(cur.strip())
    if len(chunks) > 14:
        merged = []
        step = len(chunks) / 14.0
        for i in range(14):
            a = int(i * step)
            b = int((i + 1) * step)
            merged.append('\n\n'.join(chunks[a:b]))
        chunks = [c for c in merged if c.strip()]
    return chunks


def _rw_norm_blocks(blocks):
    out = []
    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        t = str(b.get('t') or 'p').lower()
        x = str(b.get('x') or b.get('text') or '').strip()
        if not x:
            continue
        if t not in ('p', 'h2', 'h1', 'img', 'note', 'src'):
            t = 'p'
        out.append({'t': t, 'x': x})
    return out


MP_TITLE_MAX = 64


def _mp_fit_title(t):
    """公众号标题硬上限 64 字：超了草稿接口直接拒收（ret=64702 标题超出64字长度限制）。

    超长时优先收在句末/逗号处（且至少留 12 字），避免一刀切在词中间；
    收口后把尾巴上的标点剪掉，免得出现「……，」这种断头标题。
    """
    s = re.sub(r'<[^>]+>', '', str(t or '')).replace('\u3000', ' ').strip()
    s = re.sub(r'[ \t]+', ' ', s).replace('\n', ' ')
    if len(s) <= MP_TITLE_MAX:
        return s
    cut = s[:MP_TITLE_MAX]
    best = -1
    for m in re.finditer(r'[\u3002\uff01\uff1f\uff1b\uff0c\u3001\uff1a!?;,:]', cut):
        best = m.end()
    if best >= 12:
        cut = cut[:best]
    return cut.rstrip('\u3002\uff01\uff1f\uff1b\uff0c\u3001\uff1a!?;,: ').strip()


def _rw_head_is_title(p0, loose=False):
    """首行像不像原文标题：单行、不以句末标点收尾、不太长。

    loose=True 是纯排版用的——排版不改字，公众号/小红书常见的长钩子（一句话没说完）
    也照用，只要不超过 80 字；反正推送前还会统一收到 64 字。
    """
    if not p0 or _rw_is_image_url(p0) or p0.startswith('@@TABLE') or '\n' in p0:
        return False
    if re.search(r'[\u3002\uff01\uff1f!\uff1b;\uff1a:]$', p0):
        return False
    return len(p0) <= (80 if loose else 40)


def _rw_title(text, fallback):
    tpl = _rw_cfg().get('titlePrompt') or ''
    if not tpl:
        return fallback[:24]
    try:
        out = call_llm(tpl.replace('{TEXT}', text[:2600]), maxtok=300, temperature=0.7)
        j = _json_loose(out)
        t = str(j.get('title') or '').strip().strip('\u300a\u300b"\'')
        t = re.sub(r'[#*`]', '', t)
        if len(t) > 30 and '\uff0c' in t:
            head = t.split('\uff0c')[0]
            if 14 <= len(head) <= 30:
                t = head
        if len(t) >= 8:
            return t[:40]
    except Exception:
        pass
    return fallback[:24]


def _rw_plain_blocks(chunk):
    """纯排版：一个字都不改，把原文段落原样转成块，只给「像小标题的短行」套 h2 样式。

    和改写模式的唯一差别是不经模型：文字、数字、引文、图片位置全部照原文，
    所以这里只做形状判断（短、不带句末标点、逗号少 → 当小标题），不改内容。
    """
    out, cand = [], []
    for seg in chunk.split('\n\n'):
        s = seg.strip()
        if not s:
            continue
        if _rw_is_image_url(s):
            out.append({'t': 'img', 'x': s})
            cand.append(False)
            continue
        flat = re.sub(r'\s+', '', s)
        ends_like_sentence = bool(re.search(r'[\u3002\uff01\uff1f\uff1b;\uff0c,]$', flat))
        commas = flat.count('\uff0c') + flat.count(',')
        is_short = (len(flat) <= 40 and not ends_like_sentence and commas <= 1
                    and not flat.endswith('\uff1a') and not flat.endswith(':'))
        # 段内还带换行的多半是一串标签或指令行，整段留成正文，别逐行拆成小标题
        cand.append(is_short and '\n' not in s)
        out.append({'t': 'p', 'x': s})

    # 逐个定类型。编号行（0、 / 1. / 2．）本身就是一节的开头，直接当小标题；
    # 其余候选行要看它是不是「一串」——真小标题后面一定跟着正文，
    # 连着两行以上都是短句，那是一片列表，整片都当正文，否则会出现
    # 一、是标题、二、是正文、三、又是标题这种错位。
    kind = []
    for b, c in zip(out, cand):
        if b['t'] == 'img':
            kind.append('img')
        elif c and re.match(r'\d{1,2}[.\uff0e\u3001](?!\d)', b['x'].strip()):
            kind.append('h2')
        elif c:
            kind.append('?')
        else:
            kind.append('p')
    i = 0
    while i < len(kind):
        if kind[i] != '?':
            i += 1
            continue
        j = i
        while j < len(kind) and kind[j] == '?':
            j += 1
        if j - i == 1:
            kind[i] = 'h2'
        i = j
    for b, k in zip(out, kind):
        if k != 'img':
            b['t'] = k
    return out


_RW_PROMPT_HEAD = re.compile(
    r'^\s*\u63d0\u793a\u8bcd\s*[0-9\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341]*\s*[\uff5c|:\uff1a]')


def _rw_is_prompt_start(s):
    return bool(_RW_PROMPT_HEAD.match(str(s or '')))


def _rw_prompt_cont(s):
    """Does a block after a prompt header still belong to that prompt template?"""
    x = str(s or '').strip()
    if not x or _rw_is_prompt_start(x):
        return False
    if re.match(r'^\d{1,2}\s+\S{1,24}$', x):
        return False   # '02 statistics' style article section heading, not prompt content
    if re.match(r'^(?:\d{1,2}(?:[.\uff0e](?!\d)|\u3001)|[\u2460-\u2473]|[-*\u2022])\s*\S', x):
        return True
    if re.match(r'^[\u4e00-\u9fa5A-Za-z]{2,10}[\uff1a:]', x):
        return True
    if re.match(r'^(?:\u8bf7|\u4f60|\u628a|\u5148|\u518d|\u6309|\u6839\u636e|\u7ed8\u5236|\u753b|\u751f\u6210|'
                r'\u8f93\u51fa|\u5199|\u7528|\u4e0d\u8981|\u5fc5\u987b|\u82e5|\u5982\u679c|\u9700\u8981|\u8981\u6c42)', x):
        return True
    if len(x) <= 24 and not re.search(r'[\u3002\uff01\uff1f\uff1b]', x):
        return True
    if '[' in x and len(x) <= 80:
        return True
    return False


def _rw_group_prompts(blocks):
    """Turn 'prompt template' paragraphs into one structured block.

    Articles about AI tools often carry prompts like
    'Prompt 1|framework. Please draw ... Variables: ... Tasks: 1. ... 2. ...'
    The rewrite/layout pass used to flatten the whole thing into one wall of text.
    Group those paragraphs (or a single flattened paragraph) under one prompt block
    so the renderer can break header / fields / numbered items onto separate lines.
    """
    out, i, n = [], 0, len(blocks)
    while i < n:
        b = blocks[i]
        t = b.get('t')
        x = str(b.get('x') or '').strip()
        if t in ('p', 'h2', 'h1') and _rw_is_prompt_start(x):
            parts = [x]
            j = i + 1
            while j < n:
                nb = blocks[j]
                nt = nb.get('t')
                nx = str(nb.get('x') or '').strip()
                if nt not in ('p', 'h2') or not nx:
                    break
                if not _rw_prompt_cont(nx):
                    break
                if nt == 'h2' and (len(nx) > 40 or re.search(r'[\u3002\uff01\uff1f\uff1b]$', nx)):
                    break
                parts.append(nx)
                j += 1
            out.append({'t': 'prompt', 'x': '\n'.join(parts)})
            i = j
            continue
        out.append(dict(b))
        i += 1
    return out


def _rw_split_prompt_lines(text):
    """Split a prompt block into (header, [line, ...]) at field labels and item numbers."""
    raw = str(text or '').replace('\r\n', '\n').replace('\r', '\n')
    raw = re.sub(r'[ \t\u3000]+', ' ', raw)
    lines = [ln.strip() for ln in raw.split('\n') if ln.strip()]
    head, body = '', []
    if lines and _rw_is_prompt_start(lines[0]):
        l0 = lines[0]
        m = re.match(
            r'^(\u63d0\u793a\u8bcd\s*[0-9\u4e00-\u9fa5]*\s*[\uff5c|]\s*'
            r'[^\u3002\uff0c\uff1b\uff1a:]{1,24})\s*[\u3002\uff1a:]?\s*(.*)$', l0)
        if m:
            head = m.group(1).strip()
            tail = (m.group(2) or '').strip()
            if tail:
                body.append(tail)
            body.extend(lines[1:])
        else:
            head = l0
            body = lines[1:]
    else:
        body = lines
    br_num = re.compile(
        r'(?<=[\u3002\uff1b\uff01\uff1f\uff1a:])[ ]*'
        r'(?=\d{1,2}(?:[.\uff0e](?!\d)|\u3001)|[\u2460-\u2473])')
    br_lab = re.compile(
        r'(?<=[\u3002\uff1b\uff01\uff1f])[ ]*(?=[\u4e00-\u9fa5A-Za-z]{2,10}[\uff1a:])')
    out = []
    for ln in body:
        seg = br_num.sub('\n', ln)
        seg = br_lab.sub('\n', seg)
        for part in seg.split('\n'):
            part = part.strip()
            if part:
                out.append(part)
    return head, out


def _rw_blocks_for(chunk, idx, n, title):
    """Return (blocks, last_error). Falls back to the untouched sentences."""
    tpl = _rw_cfg().get('rewritePrompt') or ''
    if not tpl:
        return [{'t': 'p', 'x': x} for x in chunk.split('\n\n') if x.strip()], 'no prompt'
    prompt = (tpl.replace('{IDX}', str(idx)).replace('{N}', str(n))
              .replace('{TITLE_HINT}', title).replace('{TEXT}', chunk))
    last = ''
    for attempt in range(2):
        try:
            out = call_llm(prompt, maxtok=3200, temperature=0.55 if attempt == 0 else 0.35)
            j = _json_loose(out)
            blocks = _rw_norm_blocks(j.get('blocks') if isinstance(j, dict) else None)
            if blocks:
                return blocks, ''
            last = 'empty blocks'
        except Exception as e:
            last = str(e)[:120]
    return [{'t': 'p', 'x': x} for x in chunk.split('\n\n') if x.strip()], last


def _rw_html_p(text, color):
    return ('<p style="font-size:15px;color:#626262;text-align:justify;line-height:1.75;'
            'letter-spacing:1px;margin:0 0 13px;padding:0;">%s</p>' % _rw_inline(text, color))


def _rw_html_h2(text, color):
    return ('<h2 style="font-size:17px;font-weight:800;color:%s;line-height:1.5;'
            'margin:26px 0 12px;padding:0;">'
            '<span style="display:inline-block;width:6px;height:16px;background-color:%s;'
            'border-radius:3px;margin-right:10px;vertical-align:-2px;"></span>%s</h2>'
            % (color, color, _rw_inline(text, color)))


def _rw_html_img(url):
    # Real <img>: the wechat editor re-uploads mmbiz images on paste, so the picture shows up.
    # A bare url would arrive as plain text and no image would ever appear.
    u = _rw_esc(url)
    return ('<section style="margin:0 0 18px;text-align:center;">'
            '<img src="' + u + '" data-src="' + u + '" style="max-width:100%;height:auto;'
            'display:block;margin:0 auto;border-radius:4px;" /></section>')


def _rw_html_note(label, text, pal, kind='note'):
    bg = pal['note'] if kind == 'note' else pal['end']
    bar = pal['main'] if kind == 'note' else pal['bar']
    pad = '14px 16px' if kind == 'note' else '12px 16px'
    body_color = '#626262' if kind == 'note' else '#666666'
    lab = ''
    if label:
        lead = text.strip()
        for sep in ('\uff1a', ':', ' '):
            if lead.startswith(label + sep):
                text = lead[len(label) + 1:].strip()
                break
        else:
            if lead.startswith(label):
                text = lead[len(label):].lstrip('\uff1a: ')
        lab = ('<p style="font-size:12px;font-weight:800;letter-spacing:2px;color:%s;'
               'margin:0 0 8px;padding:0;">%s</p>'
               % (bar if kind != 'note' else pal['main'], _rw_esc(label)))
    return ('<section style="background-color:%s;border-left:3px solid %s;'
            'border-radius:0 6px 6px 0;padding:%s;margin:0 0 %s;">%s'
            '<p style="font-size:14px;color:%s;text-align:justify;line-height:1.75;'
            'letter-spacing:1px;margin:0;padding:0;">%s</p></section>'
            % (bg, bar, pad, '26px' if kind == 'note' else '24px', lab,
               body_color, _rw_inline(text, pal['main'])))


def _rw_html_prompt(text, pal):
    """Prompt template card: colored side bar + header + one short line per field/item."""
    head, lines = _rw_split_prompt_lines(text)
    color = pal['main']
    parts = ['<section style="background-color:%s;border-left:3px solid %s;'
             'border-radius:0 6px 6px 0;padding:14px 16px;margin:0 0 22px;">'
             % (pal['end'], color)]
    if head:
        parts.append('<p style="font-size:12px;font-weight:800;letter-spacing:2px;color:%s;'
                     'line-height:1.6;margin:0 0 8px;padding:0;">%s</p>'
                     % (color, _rw_esc(head)))
    total = len(lines)
    for k, ln in enumerate(lines):
        ind = ('padding-left:1.5em;text-indent:-1.5em;'
               if re.match(r'^(?:\d{1,2}(?:[.\uff0e](?!\d)|\u3001)|[\u2460-\u2473])', ln)
               else 'padding:0;')
        m = re.match(r'^([\u4e00-\u9fa5A-Za-z]{2,10}[\uff1a:])(.*)$', ln)
        if m:
            inner = ('<strong style="color:%s;font-weight:800;">%s</strong>%s'
                     % (color, _rw_esc(m.group(1)), _rw_inline(m.group(2), color)))
        else:
            inner = _rw_inline(ln, color)
        parts.append('<p style="font-size:13px;color:#555555;text-align:justify;line-height:1.85;'
                     'letter-spacing:0.3px;margin:0 0 %s;%s">%s</p>'
                     % ('6px' if k < total - 1 else '0', ind, inner))
    parts.append('</section>')
    return ''.join(parts)


def _rw_fix_blocks(blocks, keep_img_pos=False):
    """Repair seams between chunks: dangling punctuation, repeated headings, pushed images.

    keep_img_pos=True 是纯排版模式用的：图片必须留在原文那个位置，不做标题/图片互换。
    """
    out = []
    punct = '\uff0c\u3002\u3001\uff1b\uff1a\uff01\uff1f\uff09\u300b,.;:!?)]}%'
    for b in blocks:
        x = b['x']
        if b['t'] == 'p' and out and out[-1]['t'] == 'p' and x[:1] in punct:
            out[-1] = {'t': 'p', 'x': out[-1]['x'].rstrip() + x}
            continue
        if b['t'] == 'h2' and out and out[-1]['t'] == 'h2' and out[-1]['x'].strip() == x.strip():
            continue
        out.append(dict(b))
    i = 0
    while not keep_img_pos and i < len(out) - 1:
        if out[i]['t'] == 'h2' and out[i + 1]['t'] == 'img':
            out[i], out[i + 1] = out[i + 1], out[i]
            i += 2
            continue
        i += 1
    return out


def _rw_html_table(tb, pal):
    """Render one original article table as a real inline-styled <table>."""
    rows = (tb or {}).get('rows') or []
    if not rows:
        return ''
    color = pal['main']
    out = ['<section style="margin:0 0 20px;overflow-x:auto;">',
           '<table style="width:100%;border-collapse:collapse;table-layout:auto;'
           'font-size:13px;line-height:1.65;color:#444444;border:1px solid #E3E3E3;">']
    for ri, row in enumerate(rows):
        is_head = (ri == 0 and bool((tb or {}).get('head')))
        out.append('<tr>')
        for c in row:
            tag = 'th' if is_head else 'td'
            attrs = ''
            try:
                cs = int(c.get('cs') or 1)
            except Exception:
                cs = 1
            try:
                rs = int(c.get('rs') or 1)
            except Exception:
                rs = 1
            if cs > 1:
                attrs += ' colspan="%d"' % cs
            if rs > 1:
                attrs += ' rowspan="%d"' % rs
            txt = _rw_esc(str(c.get('t') or '')).replace('\n', '<br/>')
            if is_head:
                st = ('border:1px solid %s;background-color:%s;color:%s;font-weight:800;'
                      'padding:8px 10px;text-align:left;vertical-align:top;'
                      % (pal['bar'], pal['note'], color))
            else:
                st = ('border:1px solid #E3E3E3;padding:8px 10px;text-align:left;'
                      'vertical-align:top;word-break:break-word;')
            out.append('<%s%s style="%s">%s</%s>' % (tag, attrs, st, txt, tag))
        out.append('</tr>')
    out.append('</table></section>')
    return ''.join(out)


def _rw_assemble(title, blocks, pal, tables=None):
    """Build the body (no title heading) and return (inner_html, n_img).

    The title is delivered separately: the wechat editor has its own title field, so any
    heading carrying the title would only have to be deleted by hand after pasting.
    """
    color = pal['main']
    parts = []
    # drop leading headings that merely repeat the title (model sometimes echoes it)
    _tk = re.sub(r'[\s\u3000]+', '', title or '')
    while blocks and blocks[0]['t'] in ('h1', 'h2') \
            and re.sub(r'[\s\u3000]+', '', blocks[0]['x']) == _tk:
        blocks = blocks[1:]
    n_img = 0
    for b in blocks:
        t, x = b['t'], b['x']
        if t == 'h2':
            parts.append(_rw_html_h2(x, color))
        elif t == 'h1':
            parts.append('<h2 style="font-size:18px;font-weight:800;color:%s;line-height:1.5;'
                         'margin:28px 0 12px;padding:0;">%s</h2>' % (color, _rw_inline(x, color)))
        elif t == 'img':
            u = x.strip()
            parts.append(_rw_html_img(u))
            n_img += 1
        elif t == 'note':
            parts.append(_rw_html_note(_rw_msg('noteLabel', ''), x, pal, 'note'))
        elif t == 'src':
            parts.append(_rw_html_note(_rw_msg('srcLabel', ''), x, pal, 'src'))
        elif t == 'prompt':
            parts.append(_rw_html_prompt(x, pal))
        elif t == 'table':
            try:
                ti = int(str(x).strip())
            except Exception:
                ti = -1
            if tables and 0 <= ti < len(tables):
                parts.append(_rw_html_table(tables[ti], pal))
        else:
            # text only: image slots never reach the model, but strip stray tokens just in case
            clean = re.sub(r'@@(?:IMG|TABLE)\d+@@', '', x).strip()
            clean = re.sub(r'\s{2,}', ' ', clean)
            if clean:
                parts.append(_rw_html_p(clean, color))
    inner = '\n'.join(parts)
    return inner, n_img


def _rw_doc(title, inner):
    return ('<!DOCTYPE html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
            '<title>%s</title>\n</head>\n<body style="margin:0;padding:0;background-color:#ffffff;">\n'
            '<div style="%s">\n%s\n</div>\n</body>\n</html>' % (_rw_esc(title), RW_CONTAINER, inner))


def _rw_text_units(text):
    """Split into ('t', prose) / ('i', url) / ('x', table index) units.

    Images and tables never go through the model; they stay in their original spot.
    """
    units, pos = [], 0
    for m in re.finditer(r'https?://[^\s<>"\'\u3000]+|@@TABLE\d+@@', text):
        tok = m.group(0)
        mt = re.match(r'^@@TABLE(\d+)@@$', tok)
        if mt:
            seg = text[pos:m.start()]
            if seg.strip():
                units.append(('t', seg))
            units.append(('x', mt.group(1)))
            pos = m.start() + len(tok)
            continue
        u = tok.rstrip('\uff0c\u3002\uff1b\uff1a\uff09\uff3d\uff01\uff1f,.;:)]}\u300b')
        if not _rw_is_image_url(u):
            continue
        seg = text[pos:m.start()]
        if seg.strip():
            units.append(('t', seg))
        units.append(('i', u))
        pos = m.start() + len(u)
    tail = text[pos:]
    if tail.strip():
        units.append(('t', tail))
    return units


def _rw_seq(units, limit=1300):
    """Group prose into chunks while keeping every image/table in its original position."""
    seq, buf = [], ''
    for kind, val in units:
        if kind in ('i', 'x'):
            if buf.strip():
                for c in _rw_chunks(buf, limit):
                    seq.append(('t', c))
                buf = ''
            seq.append((kind, val))
        else:
            buf = (buf + '\n\n' + val) if buf else val
            if len(buf) > limit:
                cs = _rw_chunks(buf, limit)
                for c in cs[:-1]:
                    seq.append(('t', c))
                buf = cs[-1] if cs else ''
    if buf.strip():
        for c in _rw_chunks(buf, limit):
            seq.append(('t', c))
    return seq


def _rw_worker(job_id, req):
    job = REWRITE_JOBS.get(job_id) or {}

    def upd(**kw):
        job.update(kw)
        REWRITE_JOBS[job_id] = job

    t0 = time.time()
    try:
        raw = str(req.get('text') or '')
        link_title = ''
        tables = []
        if _rw_is_article_url(raw):
            upd(stage=_rw_msg('stageFetch', 'fetching article'), progress=4)
            link_title, raw, tables = _rw_fetch_article(raw)
        text = _rw_clean_text(raw)
        if len(text) < 80:
            raise RuntimeError(_rw_msg('tooShort', 'text too short'))
        if len(text) > 20000:
            text = text[:20000]
        upd(stage=_rw_msg('stageRead', 'reading'), progress=6)
        paras = _rw_paras(text)
        orig_title = link_title.strip()
        # a pasted wechat article starts with its own title line: never let it leak into the body
        layout_only = bool(req.get('layoutOnly'))
        if (not orig_title and (len(paras) > 2 or (layout_only and len(paras) >= 2))
                and _rw_head_is_title(paras[0], layout_only)):
            orig_title = paras[0]
            text = '\n'.join(paras[1:])
        seq = _rw_seq(_rw_text_units(text))
        imgs = [x for k, x in seq if k == 'i']
        n = len([x for k, x in seq if k == 't'])
        upd(total=n, images=len(imgs), origTitle=orig_title)
        fallback = orig_title or (paras[1] if len(paras) > 1 else text[:24])
        if layout_only and not orig_title and paras:
            # 没有标题行时别退到第二段：取首段的第一句话当标题，长度不够再取前 40 字
            head0 = '' if _rw_is_image_url(paras[0]) else paras[0]
            sent = re.split(r'[\u3002\uff01\uff1f]', head0)[0].strip() if head0 else ''
            if len(sent) >= 8:
                fallback = sent
            elif head0:
                fallback = head0[:40]
        upd(stage=_rw_msg('stageTitle', 'title'), progress=12)
        # 纯排版（文章排版）不改字：标题就用原文标题，抓不到才退到首段，绝不另起
        # 两种模式都要过一遍 64 字收口，否则草稿箱会以 ret=64702 拒收
        title = _mp_fit_title((orig_title or fallback) if layout_only else _rw_title(text, fallback))
        blocks, warns = [], []
        idx = 0
        for kind, val in seq:
            if time.time() - t0 > 900:
                raise RuntimeError('timeout after 900s')
            if kind == 'i':
                blocks.append({'t': 'img', 'x': val})
                continue
            if kind == 'x':
                blocks.append({'t': 'table', 'x': val})
                continue
            idx += 1
            if layout_only:
                blocks.extend(_rw_plain_blocks(val))
                continue
            upd(stage=_rw_msg('stageRewrite', 'rewriting').replace('{i}', str(idx)).replace('{n}', str(n)),
                progress=15 + int(72.0 * (idx - 1) / max(1, n)))
            got, err = _rw_blocks_for(val, idx, n, title)
            if err:
                warns.append('chunk %d fallback: %s' % (idx, err))
            blocks.extend(got)
        blocks = _rw_fix_blocks(blocks, keep_img_pos=layout_only)
        blocks = _rw_group_prompts(blocks)
        if orig_title:
            nt = re.sub(r'[\W_]+', '', orig_title)
            blocks = [b for b in blocks
                      if not (b['t'] == 'h2' and re.sub(r'[\W_]+', '', b['x']) == nt)]
        upd(stage=_rw_msg('stageBuild', 'building'), progress=92)
        pal = RW_PALETTES.get(req.get('palette') or 'blue') or RW_PALETTES['blue']
        inner, n_img = _rw_assemble(title, blocks, pal, tables=tables)
        full = _rw_doc(title, inner)
        lost = [i + 1 for i, u in enumerate(imgs) if _rw_esc(u) not in inner]
        kept = len(imgs) - len(lost)
        plain = re.sub(r'<[^>]+>', '', inner)
        upd(status='done', progress=100, stage=_rw_msg('stageDone', 'done'),
            title=title, html=full, inner=inner, imgCount=n_img, chunks=n,
            stats={'inChars': len(text), 'outChars': len(plain), 'images': len(imgs),
                   'kept': kept, 'chunks': n,
                   'seconds': round(time.time() - t0, 1)},
            warnings=warns[:6], lostImages=lost)
    except Exception as e:
        upd(status='failed', error=str(e)[:300], progress=100)


def rewrite_start(req):
    req = req or {}
    text = str(req.get('text') or '').strip()
    if not text:
        return {'ok': False, 'error': _rw_msg('noText', 'empty text')}
    for k, v in list(REWRITE_JOBS.items()):
        if v.get('status') == 'running' and (time.time() - (v.get('at') or 0)) > 1200:
            REWRITE_JOBS.pop(k, None)
    if len(REWRITE_JOBS) > 12:
        for k in sorted(REWRITE_JOBS.keys(), key=lambda x: REWRITE_JOBS[x].get('at') or 0)[:6]:
            REWRITE_JOBS.pop(k, None)
    job_id = 'rw%x' % int(time.time() * 1000)
    _eff = ai_effective() or {}
    try:
        log('[AI] 改写开始 模型=%s 来源=%s' % (_eff.get('model'), _eff.get('source')))
    except Exception:
        pass
    REWRITE_JOBS[job_id] = {'id': job_id, 'status': 'running', 'stage': '', 'progress': 1,
                            'at': time.time(), 'title': '', 'html': '', 'error': '',
                            'model': _eff.get('model') or '', 'chars': len(text)}
    threading.Thread(target=_rw_worker, args=(job_id, dict(req)), daemon=True).start()
    return {'ok': True, 'jobId': job_id, 'status': 'running'}


def rewrite_status(job_id):
    j = REWRITE_JOBS.get(job_id)
    if not j:
        return {'ok': False, 'error': _rw_msg('jobLost', 'job expired')}
    d = dict(j)
    d['ok'] = True
    d['jobId'] = job_id
    return d


COVER_DIR = os.path.join(BASE, 'data', 'covers')


def _cover_referer(url):
    _h = (urllib.parse.urlparse(url).hostname or '').lower()
    if 'qpic.cn' in _h or _h.endswith('weixin.qq.com'):
        return 'https://mp.weixin.qq.com/'   # mmbiz 只认自家 referer
    if 'xhscdn' in _h or 'xiaohongshu' in _h:
        return 'https://www.xiaohongshu.com/'
    return 'https://www.douyin.com/'


def _cover_fetch_bytes(url, timeout=20):
    """下载封面图；直连失败才走系统代理。失败返回 None。"""
    req = urllib.request.Request(url, headers={
        'User-Agent': SEARCH_UA, 'Referer': _cover_referer(url),
        'Accept': 'image/avif,image/webp,image/*,*/*;q=0.8'})
    _op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        return _op.open(req, timeout=timeout).read()
    except Exception as e1:
        if '403' in str(e1) or '404' in str(e1):
            return None
        try:
            return urllib.request.urlopen(req, timeout=timeout).read()
        except Exception:
            return None


def _xhs_canonical_urls(url):
    """小红书封面链接带签名段（sns-webpic-qc.xhscdn.com/<时间戳>/<hash>/.../<图片ID>!后缀），
    过几天签名失效就 403。去掉签名段和后缀，用图片 ID 走公共图床域名通常还能取回。"""
    try:
        u = urllib.parse.urlparse(url)
        host = (u.hostname or '').lower()
        if 'xhscdn' not in host and 'xiaohongshu' not in host:
            return []
        path = (u.path or '').split('!', 1)[0]
        img_id = path.rstrip('/').split('/')[-1]
        if not img_id or len(img_id) < 16:
            return []
        return ['https://sns-img-qc.xhscdn.com/' + img_id,
                'https://sns-img-hw.xhscdn.com/' + img_id,
                'https://ci.xiaohongshu.com/' + img_id]
    except Exception:
        return []


_COVER_NOTE_MAP = {'ts': 0.0, 'map': {}}
_COVER_NOTE_FAIL = {}
_COVER_NOTE_LOCK = threading.Lock()


def _cover_note_map():
    """封面地址 → 笔记链接（从飞书缓存反查，10 分钟刷新一次）"""
    now = time.time()
    if now - _COVER_NOTE_MAP['ts'] < 600 and _COVER_NOTE_MAP['map']:
        return _COVER_NOTE_MAP['map']
    m = {}
    try:
        for fp in sorted(glob.glob(os.path.join(tempfile.gettempdir(), 'nmc_feishu_*.ndjson'))):
            try:
                with io.open(fp, encoding='utf-8') as fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            r = json.loads(line)
                        except Exception:
                            continue
                        c = clean_cover(r.get(u'\u89c6\u9891\u94fe\u63a5/\u9996\u56fe\u94fe\u63a5'))
                        n = clean_url(r.get(u'\u7b14\u8bb0\u94fe\u63a5'))
                        if c and n:
                            m[c] = n
            except Exception:
                continue
    except Exception:
        pass
    _COVER_NOTE_MAP['ts'] = now
    _COVER_NOTE_MAP['map'] = m
    return m


def _cover_from_note(note_url):
    """多维表封面直链失效时，用已登录的小红书浏览器打开笔记链接，从笔记里取回首图。
    失败结果缓存 30 分钟，避免同一张图反复开浏览器。"""
    if not note_url or ('xiaohongshu.com' not in note_url and 'xhslink.com' not in note_url):
        return None
    key = note_url.split('?')[0]
    if time.time() - float(_COVER_NOTE_FAIL.get(key) or 0) < 1800:
        return None
    if not _COVER_NOTE_LOCK.acquire(blocking=False):
        return None
    try:
        try:
            b = _borrow_browser_images(note_url)
        except Exception as e:
            b = {'ok': False, 'error': str(e)[:100]}
        if not b.get('ok'):
            _COVER_NOTE_FAIL[key] = time.time()
            log('[COVER] 打开笔记取图失败：%s' % str(b.get('error') or '')[:100])
            return None
        for iu in (b.get('images') or [])[:2]:
            data = _cover_fetch_bytes(iu)
            if data and len(data) >= 1024:
                return data
            for cu in _xhs_canonical_urls(iu):
                data = _cover_fetch_bytes(cu)
                if data and len(data) >= 1024:
                    return data
        _COVER_NOTE_FAIL[key] = time.time()
        return None
    finally:
        _COVER_NOTE_LOCK.release()


def cover_local_path(url):
    """把封面图落到本地，返回本地文件路径；已有则直接复用。
    失效签名链依次尝试：公共图床（按图片 ID）→ 打开笔记链接取回封面。"""
    if not url:
        return None
    key = hashlib.md5(url.encode('utf-8')).hexdigest()[:20]
    try:
        os.makedirs(COVER_DIR, exist_ok=True)
    except Exception:
        return None
    fp = os.path.join(COVER_DIR, key + '.img')
    if os.path.isfile(fp) and os.path.getsize(fp) > 1024:
        return fp
    data = _cover_fetch_bytes(url)
    if not data or len(data) < 1024:
        for cu in _xhs_canonical_urls(url):
            data = _cover_fetch_bytes(cu)
            if data and len(data) >= 1024:
                break
    if not data or len(data) < 1024:
        data = None
        try:
            note_url = _cover_note_map().get(url)
            if note_url:
                log('[COVER] 封面直链失效，打开笔记取回：%s' % note_url[:80])
                data = _cover_from_note(note_url)
        except Exception as e:
            log('[WARN] cover note fallback: %s' % str(e)[:100])
    if not data or len(data) < 1024:
        return None
    try:
        with open(fp, 'wb') as f:
            f.write(data)
        return fp
    except Exception as e:
        log('[WARN] cover cache write: %s' % str(e)[:80])
        return None

def covers_warm(urls):
    """后台把封面全部落到本地，之后离线/外链失效也能显示。"""
    import threading
    todo = [u for u in (urls or []) if u][:400]

    def _run():
        # 图床会限流：并发 2 + 每张之间歇一下，403 时退避重试
        from concurrent.futures import ThreadPoolExecutor
        # 图床按 IP 限流：单线程慢速（每张 2 秒），一轮最多 40 张
        for u in todo[:40]:
            try:
                if cover_local_path(u):
                    pass
            except Exception:
                pass
            time.sleep(2.0)

    if todo:
        threading.Thread(target=_run, daemon=True).start()
    return {'queued': len(todo)}




def build_xhs():
    xs = CFG['xhs']
    tmpdir = tempfile.gettempdir()
    rows = []
    for off in (0, CFG['feishu'].get('pageSize', 2000)):
        out = os.path.join(tmpdir, 'nmc_feishu_%d.ndjson' % off)
        rows.extend(run_lark(off, out))
    # drop junk rows: no link and no title (empty collection rows)
    rows = [r for r in rows
            if clean_url(r.get(u'\u7b14\u8bb0\u94fe\u63a5'))
            or (r.get(u'\u6807\u9898') or '').strip()]

    today = datetime.date.today().isoformat()
    yday = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    max_days = int(xs.get('maxDays') or 30)
    lo_win = (datetime.date.today() - datetime.timedelta(days=max_days)).isoformat()

    # ---- daily-batch detection -------------------------------------------
    # the table is ~publish-date ascending; each collection run appends a new
    # batch at the tail, so "added today" == rows after yesterday's final count.
    counts = load_counts()
    seen = load_seen()
    boot = not seen
    base = 0
    if counts.get('date') == today:
        base = int(counts.get('base') or 0)
    else:
        base = int(counts.get('total') or 0)
    if base <= 0 or base > len(rows):
        base = detect_batch_start(rows, datetime.date.today())
    base = max(0, min(base, len(rows)))

    changed = False
    for i, r in enumerate(rows):
        k = row_key(r)
        if not k:
            continue
        if k in seen:
            continue
        seen[k] = today
        changed = True
    if changed or boot:
        save_seen(seen)
    save_counts({'date': today, 'base': base, 'total': len(rows)})

    def in_win(r):
        return str(r.get(u'\u53d1\u5e03\u65f6\u95f4') or '')[:10] >= lo_win

    def _eng(r):
        return to_int(r.get(u'\u70b9\u8d5e\u6570')) + to_int(r.get(u'\u6536\u85cf\u6570'))

    def pick_added(n):
        """n 天前首次入库的那一批（0=今天），按赞+藏排。"""
        day = (datetime.date.today() - datetime.timedelta(days=n)).isoformat()
        return sorted([r for r in rows if seen.get(row_key(r)) == day], key=_eng, reverse=True)

    def pick_pos():
        """今天入库的；今天没有就退到近 3 天入库的。
        绝不拿「近 30 天全表按累计评论」给选题排名——那是历史榜，不是今日新增。"""
        for n in range(0, 4):
            got = pick_added(n)
            if got:
                pick_pos.days = n
                return got
        pick_pos.days = -1
        return []

    def pick_pub(day):
        sel = [r for r in rows if str(r.get(u'\u53d1\u5e03\u65f6\u95f4') or '').startswith(day)]
        sel.sort(key=lambda r: to_int(r.get(u'\u8bc4\u8bba\u6570')), reverse=True)
        return sel

    def pick_recent(days):
        lo = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
        sel = [r for r in rows if str(r.get(u'\u53d1\u5e03\u65f6\u95f4') or '')[:10] >= lo]
        sel.sort(key=lambda r: to_int(r.get(u'\u8bc4\u8bba\u6570')), reverse=True)
        return sel

    def item(r):
        c = to_int(r.get(u'\u8bc4\u8bba\u6570'))
        l = to_int(r.get(u'\u70b9\u8d5e\u6570'))
        col = to_int(r.get(u'\u6536\u85cf\u6570'))
        kw = r.get(u'\u5173\u952e\u8bcd') or ''
        title = r.get(u'\u6807\u9898') or xs['untitled']
        if col > l * 1.2 and col >= 10:
            reason = xs['reasonHighCollect']
        elif c >= 20:
            reason = xs['reasonHighComment']
        else:
            reason = xs['reasonNormal']
        try:
            reason = reason.format(c=c, l=l, col=col, kw=kw)
        except Exception:
            pass
        return {
            't': title,
            'b': r.get(u'\u535a\u4e3b\u540d\u79f0') or '',
            'kw': kw,
            'c': c, 'l': l, 'col': col,
            'd': str(r.get(u'\u53d1\u5e03\u65f6\u95f4') or '')[:16],
            'url': clean_url(r.get(u'\u7b14\u8bb0\u94fe\u63a5')),
            'r': reason,
            'cover': clean_cover(r.get(u'\u89c6\u9891\u94fe\u63a5/\u9996\u56fe\u94fe\u63a5')),
            'body': (r.get(u'\u6b63\u6587\u5185\u5bb9') or '').strip()[:4000],
            # 今天才入库的行打标，供「今日新增」分组使用
            'new': (seen.get(row_key(r)) == today),
        }

    top_n = int(xs.get('topN', 8))
    min_today = int(xs.get('minToday', 5))
    groups = []
    today_rows = pick_pos()
    added_days = getattr(pick_pos, 'days', -1)
    if today_rows:
        _lbl = (xs['labelToday'] if added_days == 0
                else u'\u8fd1 %d \u5929\u65b0\u5165\u5e93' % (added_days + 1))
        groups.append({'date': today, 'label': _lbl,
                       'items': [item(r) for r in today_rows[:max(top_n, 200)]],
                       'total': len(today_rows)})
    yrows = pick_pub(yday)
    if len(today_rows) < min_today and yrows:
        groups.append({'date': yday, 'label': xs['labelYesterday'],
                       'items': [item(r) for r in yrows[:max(int(xs.get('maxYesterday', 6)), 30)]],
                       'total': len(yrows)})
    if not today_rows and not yrows:
        rec = pick_recent(3)[:max(int(xs.get('maxRecent', 6)), 30)]
        if rec:
            groups.append({'date': '', 'label': xs.get('labelRecent') or '',
                           'items': [item(r) for r in rec], 'total': len(rec)})
    # 2026-12-22：表里连续几天没有新入库时上面的 pick 全空 → groups=[] →
    # 前端 mergeTopicData 抛 "no items"，回退到 11-17 的旧快照 topics-data.json
    # （那份数据没有 cover 字段），页面看起来就是「封面全没了」。
    # 这里兜底展示最近一次入库的一批，保证接口始终有最新真实数据。
    if not groups:
        last_day = max((v for v in seen.values() if isinstance(v, str)), default='')
        batch = [r for r in rows if last_day and seen.get(row_key(r)) == last_day]
        if not batch:
            batch = sorted(rows, key=lambda r: str(r.get(u'\u53d1\u5e03\u65f6\u95f4') or ''),
                           reverse=True)[:max(top_n, 60)]
        batch.sort(key=_eng, reverse=True)
        batch = batch[:max(top_n, 200)]
        if batch:
            _lbl = (u'\u6700\u8fd1\u4e00\u6279\uff08%s \u5165\u5e93\uff09' % last_day) if last_day \
                else (xs.get('labelRecent') or u'\u6700\u8fd1\u4e00\u6279')
            groups.append({'date': '', 'label': _lbl,
                           'items': [item(r) for r in batch], 'total': len(batch)})
    # 今天真正新入库的条数（按首次见到日期统计，和「今日新增」分组同口径）
    new_in_today = sum(1 for _k, _v in seen.items() if _v == today)
    _new_rows = [r for r in rows if seen.get(row_key(r)) == today]
    _new_items = [item(r) for r in _new_rows[:300]]
    win_total = len([r for r in rows if in_win(r)])
    return {'updatedAt': now_str(),
            'xhs': {'total': len(rows), 'groups': groups,
                    'addedToday': new_in_today,
                    'addedYesterday': len(yrows),
                    'addedDays': added_days,
                    'windowTotal': win_total,
                    'newItems': _new_items,
                    'tracked': len(seen), 'firstIndex': boot, 'batchBase': base}}


AI_PATH = os.path.join(BASE, 'data', 'ai_settings.json')
AI_OUT = os.path.join(BASE, 'out', 'ai')

AI_SECTIONS = ('text', 'image', 'video')
AI_SECTION_LABEL = {'text': '生文', 'image': '生图', 'video': '生视频'}
# 默认只有这些境外接口走本地代理；其它请求直连，不用开全局 VPN，省流量
_AI_PROXY_HOSTS = ('googleapis.com', 'google.com', 'googleusercontent.com', 'gstatic.com')


def _ai_default():
    return {
        'enabled': False,
        'baseUrl': '',
        'apiKey': '',
        'model': '',
        'temperature': None,
        'maxTokens': None,
        'size': '1024x1024',
        'proxy': '',
        'proxyHosts': '',
        'models': {'text': '', 'image': '', 'video': ''},
        'caps': {'text': False, 'image': False, 'video': False},
        'lastCheck': '',
    }


def load_ai():
    """一份接口配置；能力由自检探测出来，不再让用户分段填三次"""
    d = {}
    try:
        with io.open(AI_PATH, encoding='utf-8') as f:
            d = json.load(f) or {}
    except Exception:
        d = {}
    out = _ai_default()
    for k in ('enabled', 'baseUrl', 'apiKey', 'model', 'temperature', 'maxTokens', 'size', 'proxy', 'proxyHosts', 'lastCheck'):
        if k in d and d.get(k) is not None:
            out[k] = d.get(k)
    for grp in ('models', 'caps'):
        if isinstance(d.get(grp), dict):
            for k in AI_SECTIONS:
                if k in d[grp]:
                    out[grp][k] = d[grp][k]
    out['caps'] = {k: bool(out['caps'].get(k)) for k in AI_SECTIONS}
    # 兼容上一版的三段式结构
    t = d.get('text') if isinstance(d.get('text'), dict) else None
    if t and not out['baseUrl']:
        out['baseUrl'] = t.get('baseUrl') or ''
        out['apiKey'] = t.get('apiKey') or ''
        out['model'] = t.get('model') or ''
        out['enabled'] = bool(t.get('enabled'))
        out['models']['text'] = t.get('model') or ''
    out['baseUrl'] = _norm_ai_base(out.get('baseUrl') or '')
    return out


def save_ai(d):
    d = d or {}
    dd = os.path.dirname(AI_PATH)
    if dd and not os.path.isdir(dd):
        os.makedirs(dd)
    tmp = AI_PATH + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, AI_PATH)


def builtin_models():
    g = CFG['gzh']
    fp = (g.get('modelsFile') or '').strip()
    models = []
    # 开源版默认不带模型清单：文件不存在或读不出来都不报错，界面会提示自行填接口
    if fp and os.path.isfile(fp):
        try:
            with io.open(fp, encoding='utf-8') as f:
                models = json.load(f) or []
        except Exception:
            models = []
    # 外部模型（Gemini 等）另存 data/builtin_extra.json：~/.workbuddy/models.json 会被桌面端改写，
    # 写进去的条目会丢（2026-12-30 事故：15:12 被覆盖，选中 gemini-3.8 静默回落 deepseek）
    extra_p = os.path.join(BASE, 'data', 'builtin_extra.json')
    if os.path.isfile(extra_p):
        try:
            with io.open(extra_p, encoding='utf-8') as f:
                extra = json.load(f) or []
        except Exception:
            extra = []
        by_id = {x.get('id'): x for x in extra}
        seen = set()
        merged = []
        for m in models:
            mid = m.get('id')
            merged.append(by_id.get(mid) or m)
            seen.add(mid)
        for x in extra:
            if x.get('id') not in seen:
                merged.append(x)
        models = merged
    return models


def _extra_json_path():
    return os.path.join(BASE, 'data', 'builtin_extra.json')


def _extra_vendor(base):
    host = ''
    try:
        host = (urllib.parse.urlparse(str(base or '')).netloc or '').lower()
    except Exception:
        host = ''
    if 'chatanywhere' in host:
        return 'ChatAnywhere'
    if 'google' in host:
        return 'Google'
    if 'deepseek' in host:
        return 'DeepSeek'
    if 'openai' in host:
        return 'OpenAI'
    m = re.search(r'([a-z0-9-]+)\.[a-z]+$', host)
    return (m.group(1).capitalize() if m else '') or '外部'


def register_builtin_extra(base, api_key, model_ids, proxy=''):
    """外部接口自检通过后，把模型登记进「内置接口」的模型列表（data/builtin_extra.json）。
    这样在「内置接口」下拉里选中就能直接用，不必再走外部接口开关。"""
    base = str(base or '').strip().rstrip('/')
    if base.endswith('/chat/completions'):
        base = base[:-len('/chat/completions')]
    if not base:
        return []
    path = _extra_json_path()
    try:
        with io.open(path, encoding='utf-8') as f:
            extra = json.load(f) or []
    except Exception:
        extra = []
    vendor = _extra_vendor(base)
    added = []
    for mid in model_ids:
        mid = str(mid or '').strip()
        if not mid:
            continue
        item = {'id': mid, 'name': mid, 'vendor': vendor, 'url': base,
                'apiKey': api_key or '', 'supportsToolCall': True,
                'supportsImages': False, 'supportsReasoning': False,
                'proxy': str(proxy or '').strip(), 'useCustomProtocol': False}
        hit = False
        for i, x in enumerate(extra):
            if x.get('id') == mid:
                extra[i] = item
                hit = True
                break
        if not hit:
            extra.append(item)
        if mid not in added:
            added.append(mid)
    tmp = path + '.tmp'
    with io.open(tmp, 'w', encoding='utf-8') as f:
        json.dump(extra, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return added


def _mask_key(k):
    k = str(k or '')
    if not k:
        return ''
    if len(k) <= 8:
        return k[:2] + '****'
    return k[:6] + '****' + k[-4:]


def _join_url(base, path):
    u = str(base or '').strip().rstrip('/')
    if not u:
        return ''
    if u.endswith(path):
        return u
    return u + path


def _norm_ai_base(u):
    """把常见的接口地址写法规整成 OpenAI 兼容根路径。
    Google Gemini 的兼容层在 /v1beta/openai，只填 /v1beta 所有请求都会 404。"""
    s = str(u or '').strip().rstrip('/')
    if not s:
        return ''
    low = s.lower()
    if 'generativelanguage.googleapis.com' in low and not low.endswith('/openai'):
        if re.search(r'/v1(beta)?(\d+)?$', low):
            s = s + '/openai'
        elif '/v1beta/' not in low and '/v1/' not in low:
            s = s + '/v1beta/openai'
    return s


def _net_err_text(e, base=''):
    """把底层网络错误翻成人话，别只丢一句 <urlopen error timed out>"""
    s = str(e)
    low = s.lower()
    code = _http_code_of(e)
    if code in (401, 403):
        return '密钥不对或没有权限（HTTP %d）' % code
    if code == 404:
        return '接口地址不对（404），检查地址结尾是不是 /v1 或 /v1beta/openai'
    if code == 429:
        return '被限流了（429），稍等再试'
    if 'timed out' in low or 'timeout' in low:
        hint = '连接超时：这台电脑连不上这个接口地址'
    elif 'getaddrinfo' in low or 'name or service not known' in low or 'temporary failure' in low:
        hint = '域名解析失败：这台电脑上不了这个地址'
    elif 'refused' in low:
        hint = '连接被拒绝：接口地址或端口不对'
    elif 'ssl' in low or 'certificate' in low:
        hint = 'HTTPS 握手失败：可能是网络被拦截'
    else:
        hint = '连不上接口：' + s[:120]
    if 'googleapis.com' in str(base or '').lower():
        hint += '（Google 接口要本机能走代理：开 VPN 后在「本地代理」填 http://127.0.0.1:端口，或开全局模式）'
    return hint


def _http_code_of(err):
    try:
        return int(getattr(err, 'code', 0) or 0)
    except Exception:
        return 0


def _ai_proxy_for(url, proxy=None, hosts=None):
    """只有需要翻墙的 AI 接口才走本机代理（比如快连「局域网」端口 127.0.0.1:33210），
    其它请求照旧直连 —— 不用开全局模式，也不多走流量。"""
    if proxy is None:
        try:
            proxy = load_ai().get('proxy') or ''
        except Exception:
            proxy = ''
    p = str(proxy or '').strip()
    if not p:
        return ''
    low = str(url or '').lower()
    for local in ('://127.0.0.1', '://localhost', '://[::1]'):
        if local in low:
            return ''
    if hosts is None:
        try:
            hosts = load_ai().get('proxyHosts') or ''
        except Exception:
            hosts = ''
    if isinstance(hosts, str):
        hosts = [x for x in re.split(r'[,，、;；\s]+', hosts) if x]
    if not hosts:
        hosts = list(_AI_PROXY_HOSTS)
    if any(str(h).lower() in low for h in hosts):
        return p
    return ''


def _ai_urlopen(req, timeout=60, proxy=None):
    url = getattr(req, 'full_url', None) or str(req)
    px = _ai_proxy_for(url, proxy)
    if px:
        if '://' not in px:
            px = 'http://' + px
        op = urllib.request.build_opener(urllib.request.ProxyHandler({'http': px, 'https': px}))
        return op.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _post_json(url, payload, key, timeout=60, proxy=None):
    hdr = {'Content-Type': 'application/json'}
    if key:
        hdr['Authorization'] = 'Bearer ' + str(key)
    req = urllib.request.Request(url, data=json.dumps(payload).encode('utf-8'), headers=hdr)
    with _ai_urlopen(req, timeout, proxy) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def _get_json(url, key, timeout=20, proxy=None):
    hdr = {}
    if key:
        hdr['Authorization'] = 'Bearer ' + str(key)
    req = urllib.request.Request(url, headers=hdr)
    with _ai_urlopen(req, timeout, proxy) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def guess_kind(mid):
    s = str(mid or '').lower()
    if re.search(r'(dall-?e|gpt-image|image|flux|diffusion|sdxl|midjourney|seedream|kolors|sd3|imagen)', s):
        return 'image'
    if re.search(r'(sora|veo|kling|hailuo|runway|video|seedance|pika|cogvideo|wanx)', s):
        return 'video'
    if re.search(r'(whisper|tts|embed|moderation|rerank)', s):
        return ''
    return 'text'


def _list_models(base, key, proxy=None):
    try:
        j = _get_json(_join_url(base, '/models'), key, 25, proxy)
    except Exception as e:
        return [], '拉取模型列表失败：' + str(e)[:120]
    ids = []
    raw = j.get('data') if isinstance(j, dict) else None
    if raw is None and isinstance(j, dict):
        raw = j.get('models')
    for it in (raw or []):
        mid = it.get('id') if isinstance(it, dict) else str(it)
        if mid:
            ids.append(str(mid))
    return ids, ''


def ai_probe_text(sec):
    url = _join_url(sec.get('baseUrl'), '/chat/completions')
    if not url or not sec.get('model'):
        return {'ok': False, 'error': '没填接口地址或模型名'}
    # max_tokens 留太小时，带思考模式的模型（如 gemini-2.5-flash）会把额度全用在思考上，
    # 返回 content 为空 —— 自检会误判「接口通了但没返回文字」。给足 512。
    payload = {'model': sec['model'], 'stream': False, 'max_tokens': 512,
               'messages': [{'role': 'user', 'content': '只回复两个字：正常'}]}
    t0 = time.time()
    # 模型偶发 503（high demand）是暂时的，自检重试两次再判失败，避免把还能用的模型误判成不可用
    j = None
    last_err = None
    import urllib.error as _ue
    for _attempt in range(3):
        try:
            j = _post_json(url, payload, sec.get('apiKey'), 120, sec.get('proxy'))
            last_err = None
            break
        except _ue.HTTPError as e:
            last_err = e
            if e.code == 503 and _attempt < 2:
                time.sleep(3 + 3 * _attempt)
                continue
            break
        except Exception as e:
            last_err = e
            break
    try:
        if last_err is not None:
            raise last_err
        txt = ''
        try:
            txt = j['choices'][0]['message'].get('content') or ''
        except Exception:
            txt = ''
        if not txt:
            return {'ok': False, 'ms': int((time.time() - t0) * 1000),
                    'error': '接口通了但没返回文字：' + json.dumps(j)[:120]}
        return {'ok': True, 'ms': int((time.time() - t0) * 1000), 'reply': str(txt).strip()[:40]}
    except Exception as e:
        return {'ok': False, 'ms': int((time.time() - t0) * 1000),
                'error': _net_err_text(e, sec.get('baseUrl'))[:200]}


def ai_probe_image(sec, save_dir=None, prompt=None):
    url = _join_url(sec.get('baseUrl'), '/images/generations')
    if not url or not sec.get('model'):
        return {'ok': False, 'error': '没填接口地址或模型名'}
    payload = {'model': sec['model'],
               'prompt': prompt or 'a plain white square with a small blue dot',
               'n': 1, 'size': sec.get('size') or '1024x1024', 'response_format': 'b64_json'}
    t0 = time.time()
    try:
        j = _post_json(url, payload, sec.get('apiKey'), 180, sec.get('proxy'))
    except Exception as e:
        hint = '该接口没有 /images/generations，判定为不支持生图' if _http_code_of(e) in (404, 405) else ''
        return {'ok': False, 'ms': int((time.time() - t0) * 1000), 'error': hint or str(e)[:160]}
    item = {}
    try:
        item = (j.get('data') or [{}])[0]
    except Exception:
        item = {}
    b64 = item.get('b64_json') or ''
    link = item.get('url') or ''
    if not b64 and not link:
        return {'ok': False, 'ms': int((time.time() - t0) * 1000),
                'error': '返回里没有图片：' + json.dumps(j)[:120]}
    path = ''
    try:
        d = save_dir or AI_OUT
        if not os.path.isdir(d):
            os.makedirs(d)
        path = os.path.join(d, 'probe_%s.png' % time.strftime('%Y%m%d_%H%M%S'))
        if b64:
            with open(path, 'wb') as f:
                f.write(base64.b64decode(b64))
        else:
            with open(path, 'wb') as f:
                f.write(_ai_urlopen(link, 90, sec.get('proxy')).read())
    except Exception:
        path = ''
    return {'ok': True, 'ms': int((time.time() - t0) * 1000),
            'file': ('/out/ai/' + os.path.basename(path)) if path else ''}


def ai_probe_video(sec):
    if not sec.get('baseUrl') or not sec.get('model'):
        return {'ok': False, 'error': '没填接口地址或模型名'}
    tried = []
    for path in ('/video/generations', '/videos'):
        url = _join_url(sec.get('baseUrl'), path)
        payload = {'model': sec['model'],
                   'prompt': 'a blue dot slowly moving on white', 'duration': 3}
        t0 = time.time()
        try:
            j = _post_json(url, payload, sec.get('apiKey'), 120, sec.get('proxy'))
            jid = j.get('id') or j.get('task_id') or j.get('job_id') or ''
            u = ''
            try:
                u = (j.get('data') or [{}])[0].get('url') or ''
            except Exception:
                u = j.get('url') or ''
            if jid or u:
                return {'ok': True, 'ms': int((time.time() - t0) * 1000),
                        'endpoint': path, 'jobId': str(jid)[:40], 'url': str(u)[:120]}
            tried.append(path + ' 返回里没有任务号或地址')
        except Exception as e:
            if _http_code_of(e) in (404, 405):
                tried.append(path + ' 不存在')
                continue
            return {'ok': False, 'error': path + ' 调用失败：' + str(e)[:140]}
    return {'ok': False,
            'error': '视频端点不通：' + '；'.join(tried)[:160] +
                     '（该服务可能没有 OpenAI 兼容的视频接口）'}


def ai_effective(section='text'):
    """实际调用用的配置：启用了外部接口就用它，否则文本回落到内置"""
    a = load_ai()
    picked = (a.get('models') or {}).get(section) or (a.get('model') if section == 'text' else '')
    if a.get('enabled') and a.get('baseUrl') and picked and (a.get('caps') or {}).get(section):
        base = a['baseUrl']
        path = {'text': '/chat/completions', 'image': '/images/generations',
                'video': '/video/generations'}[section]
        return {'source': 'custom', 'section': section, 'model': picked,
                'url': _join_url(base, path), 'apiKey': a.get('apiKey') or '',
                'temperature': a.get('temperature'), 'maxTokens': a.get('maxTokens') or None,
                'size': a.get('size') or '1024x1024', 'vision': False}
    if section != 'text':
        return None
    models = builtin_models()
    mid = CFG['gzh'].get('modelId')
    m = None
    for x in models:
        if x.get('id') == mid:
            m = x
            break
    if m is None and models:
        try:
            log('[AI] 警告：模型列表里没有 %r，回落到 %r' % (mid, models[0].get('id')))
        except Exception:
            pass
        m = models[0]
    if not m:
        return None
    u = _join_url(m.get('url'), '/chat/completions')
    return {'source': 'builtin', 'section': 'text', 'model': m.get('id'), 'url': u,
            'apiKey': m.get('apiKey') or '', 'temperature': CFG['gzh'].get('temperature'),
            'maxTokens': None, 'size': '', 'vision': bool(m.get('supportsImages')),
            'proxy': m.get('proxy') or ''}


def ai_public():
    a = load_ai()
    text_eff = ai_effective('text') or {}
    models = [{'id': x.get('id'), 'url': x.get('url'), 'vendor': x.get('vendor') or '',
               'vision': bool(x.get('supportsImages'))}
              for x in builtin_models()]
    return {
        'current': {
            'source': text_eff.get('source'), 'model': text_eff.get('model'),
            'url': text_eff.get('url'), 'apiKey': _mask_key(text_eff.get('apiKey')),
            'temperature': text_eff.get('temperature'), 'vision': bool(text_eff.get('vision')),
        },
        'builtin': {'modelId': CFG['gzh'].get('modelId'),
                    'temperature': CFG['gzh'].get('temperature'), 'models': models},
        'config': {
            'enabled': bool(a.get('enabled')),
            'baseUrl': a.get('baseUrl') or '',
            'model': a.get('model') or '',
            'apiKeyMasked': _mask_key(a.get('apiKey')),
            'hasKey': bool(a.get('apiKey')),
            'temperature': a.get('temperature'),
            'maxTokens': a.get('maxTokens'),
            'size': a.get('size') or '',
            'proxy': a.get('proxy') or '',
            'proxyHosts': a.get('proxyHosts') or '',
            'models': a.get('models') or {},
            'caps': a.get('caps') or {},
            'lastCheck': a.get('lastCheck') or '',
        },
        'path': AI_PATH,
    }


def ai_detect(cfg):
    """一次探测：拉模型列表 → 按名字分类 → 每类挑候选真机验证 → 结论写回配置"""
    base = str(cfg.get('baseUrl') or '').strip()
    key = str(cfg.get('apiKey') or '').strip()
    prefer = str(cfg.get('model') or '').strip()
    # 模型名支持一次填多个（逗号 / 顿号 / 空格分隔），按顺序当候选
    prefer_list = [x for x in re.split(r'[,，、;；\s]+', prefer) if x]
    size = str(cfg.get('size') or '1024x1024')
    if not base:
        return {'ok': False, 'error': '没填接口地址'}

    ids, list_err = _list_models(base, key, cfg.get('proxy'))
    catalog = [{'id': i, 'kind': guess_kind(i)} for i in ids]
    for p in reversed(prefer_list):
        catalog = [c for c in catalog if c['id'] != p]
        catalog.insert(0, {'id': p, 'kind': guess_kind(p)})

    caps = {'text': False, 'image': False, 'video': False}
    picked = {'text': '', 'image': '', 'video': ''}
    detail = {}
    notes = []
    if list_err:
        notes.append(list_err)

    for kind in AI_SECTIONS:
        cands = [c['id'] for c in catalog if c['kind'] == kind]
        if kind == 'text' and prefer_list:
            for p in reversed(prefer_list):
                if p not in cands:
                    cands.insert(0, p)
        cands = cands[:3]
        if not cands:
            detail[kind] = {'ok': False, 'error': '模型列表里没找到%s类模型' % AI_SECTION_LABEL[kind]}
            continue
        last = {}
        for mid in cands:
            sec = {'baseUrl': base, 'model': mid, 'apiKey': key, 'size': size,
                   'proxy': cfg.get('proxy')}
            if kind == 'text':
                r = ai_probe_text(sec)
            elif kind == 'image':
                r = ai_probe_image(sec)
            else:
                r = ai_probe_video(sec)
            last = r
            if r.get('ok'):
                caps[kind] = True
                picked[kind] = mid
                detail[kind] = {'ok': True, 'model': mid, 'ms': r.get('ms'),
                                'file': r.get('file') or '', 'endpoint': r.get('endpoint') or ''}
                break
        if kind not in detail:
            detail[kind] = dict(last or {'ok': False, 'error': '探测失败'})
            detail[kind]['model'] = cands[0]

    return {'ok': True, 'caps': caps, 'models': picked, 'catalog': catalog,
            'detail': detail, 'notes': notes, 'listError': list_err,
            'checkedAt': time.strftime('%Y-%m-%d %H:%M:%S')}


def call_llm(prompt, maxtok=2600, temperature=None):
    eff = ai_effective()
    if not eff:
        raise RuntimeError('没有可用模型（内置配置为空）')
    payload = {
        'model': eff['model'],
        'messages': [{'role': 'user', 'content': prompt}],
        'max_tokens': eff.get('maxTokens') or maxtok,
        'stream': False,
    }
    t = temperature if temperature is not None else eff.get('temperature')
    if t is not None:
        try:
            payload['temperature'] = float(t)
        except Exception:
            pass
    req = urllib.request.Request(
        eff['url'],
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json',
                 'Authorization': 'Bearer ' + str(eff.get('apiKey', ''))})
    raw = _ai_urlopen(req, 120, eff.get('proxy') or None).read().decode('utf-8', 'replace')
    j = json.loads(raw)
    return j['choices'][0]['message'].get('content') or ''


def _vision_model():
    g = CFG['gzh']
    fp = (g.get('modelsFile') or '').strip()
    models = []
    # 开源版默认不带模型清单：文件不存在或读不出来都不报错，界面会提示自行填接口
    if fp and os.path.isfile(fp):
        try:
            with io.open(fp, encoding='utf-8') as f:
                models = json.load(f) or []
        except Exception:
            models = []
    for mid in ('hy4flash', 'deepseek-v4.1-flash', 'glm-5.3', 'kimi-k3.1-pro'):
        for x in models:
            if x.get('id') == mid:
                return x
    for x in models:
        if x.get('supportsImages'):
            return x
    return models[0] if models else None


def call_vision(prompt, image_path, maxtok=1000):
    m = _vision_model()
    if not m or not os.path.isfile(image_path):
        return ''
    send_path = image_path
    tmp_path = ''
    try:
        from PIL import Image
        im = Image.open(image_path).convert('RGB')
        im.thumbnail((1100, 1100))
        tmp = tempfile.NamedTemporaryFile(suffix='.jpg', delete=False)
        tmp_path = tmp.name
        tmp.close()
        im.save(tmp_path, quality=84)
        send_path = tmp_path
    except Exception:
        pass
    mime = mimetypes.guess_type(send_path)[0] or 'image/jpeg'
    with open(send_path, 'rb') as f:
        b64 = base64.b64encode(f.read()).decode('ascii')
    if tmp_path:
        try:
            os.remove(tmp_path)
        except Exception:
            pass
    payload = {
        'model': m['id'],
        'messages': [{'role': 'user', 'content': [
            {'type': 'text', 'text': prompt},
            {'type': 'image_url', 'image_url': {
                'url': 'data:' + mime + ';base64,' + b64, 'detail': 'high'}}
        ]}],
        'max_tokens': maxtok,
        'stream': False,
    }
    req = urllib.request.Request(
        m['url'], data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json',
                 'Authorization': 'Bearer ' + str(m.get('apiKey', ''))})
    raw = _ai_urlopen(req, 300).read().decode('utf-8', 'replace')
    j = json.loads(raw)
    return j['choices'][0]['message'].get('content') or ''


def describe_evidence_images(paths, label, prompt):
    out = []
    for i, p in enumerate(paths or []):
        if not p or not os.path.isfile(p):
            continue
        try:
            desc = call_vision(prompt, p)
            if desc:
                out.append('【%s%d】%s' % (label, i + 1, desc.strip()))
        except Exception as e:
            out.append('【%s%d】画面分析失败：%s' % (label, i + 1, str(e)[:100]))
    return out


def _json_loose(s):
    """Extract the first JSON object from an LLM reply that may wrap it in prose."""
    s = (s or '').strip()
    s = re.sub(r'^```(?:json)?\s*|\s*```$', '', s)
    m = re.search(r'\{[\s\S]*\}', s)
    if not m:
        raise ValueError('no JSON object in reply')
    return json.loads(m.group(0))


def _xhs_fetch_for_analyze(url):
    """爆款拆解用的小红书抓取：接口 -> 已登录账号浏览器 -> 下载视频 -> 抽帧+转写 -> 交给拆解"""
    title, desc, vids = '', '', []
    via = ''
    api = xhs_api_note(url)
    if api.get('ok'):
        title = (api.get('title') or '').strip()
        desc = (api.get('desc') or '').strip()
        vids = [v for v in (api.get('videos') or []) if v.startswith('http')]
        via = 'xhs-api'
    if not vids or not (title or desc):
        d = _logged_fetch(url, visible=False)
        if d.get('ok'):
            body = (d.get('text') or '').strip()
            _bad = ('当前笔记暂时无法浏览', '网络存在风险', '页面不见了', '仅支持在小红书 APP 内查看',
                    '打开 APP 查看', '安全限制')
            _t = d.get('title') or ''
            if any(b in body[:300] or b in _t for b in _bad):
                return {'ok': False, 'blocked': True,
                        'error': '这条小红书被平台限制（App 独占或访问受限），登录浏览器也读不到'}
            title = title or (d.get('title') or '').strip()
            desc = desc or body
            vids = vids or [v for v in (d.get('videos') or []) if v.startswith('http')]
            via = via or 'logged-browser'
    if not (title or desc or vids):
        return {'ok': False, 'error': '没读到这条笔记的内容'}

    evidence = {'images': [], 'frames': [], 'contact': ''}
    spoken = ''
    if vids:
        fp, err = _download_media(vids[0])
        if fp:
            evdir = os.path.join(AI_OUT, 'analyze_%d' % int(time.time()))
            try:
                if not os.path.isdir(evdir):
                    os.makedirs(evdir)
                import deep_fetch as _DF
                frames, contact = _DF.extract_frames(fp, evdir)
                evidence['frames'] = frames or []
                evidence['contact'] = contact or ''
            except Exception as e:
                log('[WARN] 拆解抽帧失败：%s' % str(e)[:100])
            try:
                tr = _local_transcribe(fp)
                if tr.get('ok'):
                    spoken = (tr.get('transcript') or '').strip()
            except Exception as e:
                log('[WARN] 拆解转写失败：%s' % str(e)[:100])

    text = '\n'.join([x for x in [title, desc, ('【口播】\n' + spoken) if spoken else ''] if x]).strip()
    if len(text) < 20:
        return {'ok': False, 'error': '读到的内容太少，无法拆解'}
    return {'ok': True, 'title': title, 'text': text, 'platform': 'xhs',
            'deep': via + ('+video' if vids else ''), 'evidence': evidence,
            'videos': vids[:2], 'spoken': spoken}


def _analyze_worker(job_id, req):
    try:
        r = hub_analyze(req)
    except Exception as e:
        r = {'ok': False, 'error': '拆解异常：' + str(e)[:200]}
    with _EXTRACT_LOCK:
        j = _EXTRACT_JOBS.get(job_id) or {}
        j['status'] = 'done' if (r or {}).get('ok') else 'error'
        j['result'] = r
        j['finishedAt'] = time.time()
        _EXTRACT_JOBS[job_id] = j


def analyze_start(req):
    url = str((req or {}).get('url') or '').strip()
    if not url:
        return {'ok': False, 'error': '缺少链接'}
    job_id = 'an%x' % int(time.time() * 1000)
    with _EXTRACT_LOCK:
        _EXTRACT_JOBS[job_id] = {'id': job_id, 'url': url, 'status': 'running',
                                 'createdAt': time.time(), 'result': None,
                                 'stage': 'analyzing', 'hint': '正在抓取内容并拆解…'}
    threading.Thread(target=_analyze_worker, args=(job_id, dict(req or {})), daemon=True).start()
    return {'ok': True, 'jobId': job_id, 'status': 'running'}


def hub_analyze(req):
    url = (req.get('url') or '').strip()
    text = (req.get('text') or '').strip()
    fetched_title, evidence, deep = '', {}, ''
    fetch_error = ''
    if url and HUB is not None:
        if 'xiaohongshu.com' in url or 'xhslink.com' in url:
            f = _xhs_fetch_for_analyze(url)
        else:
            f = HUB.fetch(url)
        if f.get('ok'):
            text = f.get('text') or text
            fetched_title = f.get('title') or ''
            evidence = f.get('evidence') or {}
            deep = f.get('deep') or ''
        else:
            fetch_error = f.get('error') or 'fetch failed'
    if not text:
        return {'ok': False, 'error': fetch_error or 'empty text'}

    tx = HUB.texts() if HUB is not None else {}
    image_prompt = tx.get('image_describe_prompt', '')
    visual_lines = []
    if evidence:
        visual_lines += describe_evidence_images(
            evidence.get('images') or [], 'Image', image_prompt)
        visual_lines += describe_evidence_images(
            evidence.get('frames') or [], 'Frame', image_prompt)
    evidence_text = '\n'.join(
        ['原文标题：' + (fetched_title or req.get('title') or '未见相关证据'),
         '采集深度：' + (deep or '基础抓取'),
         '正文 / OCR / 口播文字：',
         text[:20000]]
        + (['逐张画面分析：'] + visual_lines if visual_lines else ['逐张画面分析：未见相关证据']))

    brief = tx.get('analyze_vision_prompt') or tx.get('analyze_prompt', '')
    raw = call_llm(brief + evidence_text[:60000], 2600, temperature=0.2)
    obj = _json_loose(raw)
    keep = {}
    for k in ('title', 'content_summary', 'visual_summary', 'evidence',
              'audience', 'scene', 'pain', 'emotion', 'hook', 'one_liner',
              'why_viral', 'how_to_learn'):
        keep[k] = str(obj.get(k) or '')[:2200]
    keep['source_title'] = fetched_title or (req.get('title') or '')[:200]
    keep['deep'] = deep[:400]
    keep['visual_detail'] = '\n'.join(visual_lines)[:8000]
    title = (req.get('title') or '').strip() or keep.get('title') or keep.get('hook') or text[:40]
    saved = HUB.save({'title': title[:80], 'text': evidence_text[:20000],
                      'source': url, 'kind': 'brief', 'platform': 'brief',
                      'tags': ['爆款拆解'], 'extra': keep}) if HUB is not None else None
    return {'ok': True, 'analysis': keep, 'evidence': evidence,
            'visualLines': visual_lines, 'saved': saved}


_TRANS_MARK = '[' + '\u89c6\u9891\u53e3\u64ad\u8f6c\u5199' + ']'


def _pick_transcript(text):
    """Pull the ASR block out of a deep-fetch text blob. Never invents text."""
    t = text or ''
    i = t.find(_TRANS_MARK)
    if i < 0:
        return ''
    s = t[i + len(_TRANS_MARK):]
    m = re.search(r'\n\s*\[[^\]\n]{2,24}\]\s*\n', s)
    if m:
        s = s[:m.start()]
    return s.strip()


def _asr_warnings(t):
    """Heuristics only; used to refuse junk before it reaches the user."""
    w = []
    n = len(t)
    if n < 40:
        w.append('\u8f6c\u5199\u53ea\u6709 %d \u5b57\uff0c\u53ef\u80fd\u89c6\u9891\u65e0\u4eba\u58f0\u6216\u53ea\u5f55\u5230\u5f00\u5934' % n)
    for k in (8, 10, 12, 16, 20):
        m = re.search(r'(.{%d,60}?)\1{2,}' % k, t)
        if m:
            w.append('\u68c0\u6d4b\u5230\u7591\u4f3c\u91cd\u590d\u5faa\u73af\u7247\u6bb5\uff1a\u300c%s\u300d' % m.group(1)[:18])
            break
    if '\ufffd' in t:
        w.append('\u542b %d \u4e2a\u4e71\u7801\u5b57\u7b26' % t.count('\ufffd'))
    return w


def _nums(s):
    return set(re.findall(r'\d+(?:\.\d+)?%?', s or ''))


def _align_title_terms(title, text):
    """Fix same-sounding English terms using the note title as ground truth.

    ASR often turns "skill" into "Scale". The title is authored by the creator,
    so it is safe to use only for spelling alignment, never for adding content.
    """
    import difflib
    good_terms = set(re.findall(r'[A-Za-z][A-Za-z0-9\-]{2,}', title or ''))
    if not good_terms:
        return text, []
    toks = set(re.findall(r'[A-Za-z][A-Za-z0-9\-]{2,}', text))
    low = set(t.lower() for t in toks)
    fixes = []
    for good in good_terms:
        if good.lower() in low:
            continue
        cand = difflib.get_close_matches(good, list(toks), n=1, cutoff=0.6)
        if not cand:
            continue
        bad = cand[0]
        new = re.sub(r'(?<![A-Za-z])' + re.escape(bad) + r'(?![A-Za-z])', good, text)
        if new != text:
            fixes.append(bad + '\u2192' + good)
            text = new
            toks.discard(bad)
            toks.add(good)
            low.add(good.lower())
    return text, fixes


def _split_sentences(t):
    parts = re.split(r'(?<=[。！？!?；;\n])', t or '')
    out = []
    for p in parts:
        p = p or ''
        if not p.strip():
            continue
        # ASR 常整段无标点：按 ~220 字切块，让模型逐块补标点、断句
        while len(p) > 260:
            cut = p.rfind(' ', 0, 220)
            if cut < 120:
                for mark in ('，', '、', ' '):
                    cut = p.rfind(mark, 0, 220)
                    if cut >= 120:
                        break
            if cut < 120:
                cut = 220
            out.append(p[:cut])
            p = p[cut:]
        if p.strip():
            out.append(p)
    return out


def _proofread_sentences(clean, title, tx, warnings):
    """分块校对：每块单独请求，逐块校验数字与长度；某块不合格只保留该块原文，
    不再因为整体句数对不上而把全部校对扔掉。"""
    chunks = _split_sentences(clean)
    if not chunks or len(clean) < 40:
        return '', []
    prompt = ('你是中文语音转写校对员。下面是视频口播转写的一段（机器直出，可能没有标点）。\n'
              '必须做：①改同音/近音错别字和明显识别错误；②补全标点；③按语义断句，长句该断就断。\n'
              '严禁：增删实词、改变说法、补写解释、合并不同内容。\n'
              '数字、英文缩写、专有名词必须原样保留。\n'
              '只输出严格 JSON：{"text":"校对后的这一段"}')
    fixed = []
    changed = 0
    for chunk in chunks:
        src = chunk
        if not src.strip():
            fixed.append(src)
            continue
        ctx = ('\n\n【视频原标题（仅用于统一专有名词写法）】\n' + title[:80]) if title else ''
        try:
            reply = call_llm(prompt + ctx + '\n\n【待校对】\n' + src, 1200, temperature=0.1)
            obj = _json_loose(reply)
            cand = str(obj.get('text') or '').strip()
        except Exception as e:
            warnings.append('部分片段校对失败（' + str(e)[:40] + '），该段保留原样')
            fixed.append(src)
            continue
        if not cand:
            fixed.append(src)
            continue
        r = len(cand) / float(max(1, len(src)))
        if _nums(cand) != _nums(src) or r < 0.9 or r > 1.45:
            fixed.append(src)   # 这块不可信，保留原文
            continue
        # 首尾锚定：校对只能改字和标点，不能吞句子。首6字/尾6字对不上就保留原文
        _sk = re.sub(r'[^\w\u4e00-\u9fa5]', '', src)
        _ck = re.sub(r'[^\w\u4e00-\u9fa5]', '', cand)
        if len(_sk) >= 12 and (not _ck.startswith(_sk[:6]) or not _ck.endswith(_sk[-6:])):
            fixed.append(src)
            continue
        fixed.append(cand)
        changed += 1
    out = ''.join(fixed).strip()
    if not changed:
        warnings.append('校对没有产生可用改动，已保留原始转写')
        return '', []
    r = len(out) / float(max(1, len(clean)))
    if not (0.85 <= r <= 1.45):
        warnings.append('校对后总长度偏差过大，已保留原始转写')
        return '', []
    return out, []


import threading

_EXTRACT_JOBS = {}
_EXTRACT_LOCK = threading.Lock()


def _extract_worker(job_id, req):
    try:
        r = hub_transcript(req)
    except Exception as e:
        r = {'ok': False, 'error': '提取异常：' + str(e)[:200]}
    with _EXTRACT_LOCK:
        j = _EXTRACT_JOBS.get(job_id) or {}
        j['status'] = 'done' if (r or {}).get('ok') else 'error'
        j['result'] = r
        j['finishedAt'] = time.time()
        _EXTRACT_JOBS[job_id] = j


def extract_start(req):
    url = str((req or {}).get('url') or '').strip()
    if not url:
        return {'ok': False, 'error': '缺少链接'}
    job_id = 'ex%x' % int(time.time() * 1000)
    with _EXTRACT_LOCK:
        _EXTRACT_JOBS[job_id] = {'id': job_id, 'url': url, 'status': 'running',
                                 'createdAt': time.time(), 'result': None}
        if len(_EXTRACT_JOBS) > 20:
            for k in sorted(_EXTRACT_JOBS, key=lambda x: _EXTRACT_JOBS[x].get('createdAt', 0))[:len(_EXTRACT_JOBS) - 20]:
                _EXTRACT_JOBS.pop(k, None)
    threading.Thread(target=_extract_worker, args=(job_id, req), daemon=True).start()
    return {'ok': True, 'jobId': job_id, 'status': 'running'}


def extract_status(job_id):
    with _EXTRACT_LOCK:
        j = _EXTRACT_JOBS.get(job_id)
        j = dict(j) if j else None
    if not j:
        return {'ok': False, 'error': '任务不存在或已过期', 'status': 'missing'}
    return {'ok': True, 'jobId': job_id, 'status': j.get('status'),
            'elapsed': int(time.time() - (j.get('createdAt') or time.time())),
            'stage': j.get('stage') or '', 'hint': j.get('hint') or '',
            'result': j.get('result')}


def _local_transcribe(path):
    """本地视频/音频转写：ffmpeg 抽音轨 -> faster-whisper -> 分块校对"""
    if not path or not os.path.isfile(path):
        return {'ok': False, 'error': '文件不存在：' + str(path)[:120]}
    wav = ''
    try:
        os.environ.setdefault('HF_HUB_OFFLINE', '1')
        import tempfile as _tf
        import subprocess as _sp
        wav = os.path.join(_tf.gettempdir(), 'nmc_%d.wav' % int(time.time() * 1000))
        ff = ['ffmpeg', '-y', '-i', path, '-vn', '-ac', '1', '-ar', '16000', wav]
        r = _sp.run(ff, stdout=_sp.PIPE, stderr=_sp.PIPE, timeout=900,
                    creationflags=getattr(_sp, 'CREATE_NO_WINDOW', 0))
        if r.returncode != 0 or not os.path.isfile(wav):
            return {'ok': False, 'error': '抽音轨失败（ffmpeg）：' + (r.stderr or b'').decode('utf-8', 'replace')[-160:]}
        from faster_whisper import WhisperModel
        # 用户要求准确优先：用 medium（本地已缓存），比 small 慢约 2 倍但错字明显少
        model = WhisperModel('medium', device='cpu', compute_type='int8')
        segs, _info = model.transcribe(wav, language='zh', beam_size=5, vad_filter=True)
        txt = ''.join((x.text or '') for x in segs).strip()
        if not txt:
            return {'ok': False, 'error': '没识别到人声（可能是纯音乐或无人声）'}
        warnings = []
        final, proof = txt, False
        try:
            if HUB is not None and len(txt) >= 40:
                fixed, _ = _proofread_sentences(txt, '', HUB.texts(), warnings)
                if fixed:
                    final, proof = fixed, True
        except Exception as e:
            warnings.append('校对未执行（' + str(e)[:50] + '），已保留原始转写')
        return {'ok': True, 'transcript': final, 'raw': txt, 'chars': len(final),
                'mode': 'local', 'proofread': proof, 'title': os.path.basename(path),
                'warnings': warnings}
    except Exception as e:
        return {'ok': False, 'error': '本地转写失败：' + str(e)[:180]}
    finally:
        try:
            if wav and os.path.isfile(wav):
                os.remove(wav)
        except Exception:
            pass


def _local_worker(job_id, path):
    try:
        r = _local_transcribe(path)
    except Exception as e:
        r = {'ok': False, 'error': '本地转写异常：' + str(e)[:180]}
    with _EXTRACT_LOCK:
        j = _EXTRACT_JOBS.get(job_id) or {}
        j['status'] = 'done' if (r or {}).get('ok') else 'error'
        j['result'] = r
        j['finishedAt'] = time.time()
        _EXTRACT_JOBS[job_id] = j


def local_start(req):
    path = str((req or {}).get('path') or '').strip()
    if not path or not os.path.isfile(path):
        return {'ok': False, 'error': '文件路径无效'}
    job_id = 'lc%x' % int(time.time() * 1000)
    with _EXTRACT_LOCK:
        _EXTRACT_JOBS[job_id] = {'id': job_id, 'url': path, 'status': 'running',
                                 'createdAt': time.time(), 'result': None}
    threading.Thread(target=_local_worker, args=(job_id, path), daemon=True).start()
    return {'ok': True, 'jobId': job_id, 'status': 'running'}


YXER_DIR = os.path.join(BASE, 'engine', 'yxer-multi')


def _xhs_accounts():
    """从发布引擎的账号表里取小红书账号（跳过禁用名单里的账号）"""
    fp = os.path.join(YXER_DIR, 'data', 'accounts.json')
    out = []
    try:
        with io.open(fp, encoding='utf-8') as f:
            arr = json.load(f) or []
        for a in arr:
            if a.get('platform') == 'xiaohongshu':
                out.append({'id': a.get('id'), 'nickname': a.get('nickname') or ''})
    except Exception:
        pass
    ban = 'xiaohongshu-000000000000000000000000'   # 示例：禁用名单里的账号 ID，按需改成你自己的
    return [a for a in out if a['id'] != ban]


def _logged_fetch(url, account_id=None, visible=False, wait_verify=0, timeout=300):
    """调 Node 脚本，用已登录账号浏览器打开链接，取标题/正文/视频地址"""
    script = os.path.join(YXER_DIR, 'xhs_logged_fetch.js')
    if not os.path.isfile(script):
        return {'ok': False, 'error': '抓取脚本不存在：' + script}
    acc = account_id
    if not acc:
        cands = _xhs_accounts()
        if not cands:
            return {'ok': False, 'error': '本机没有可用的小红书登录账号'}
        acc = cands[0]['id']
    cmd = [_node_exe(), script, acc, url]
    if visible:
        cmd.append('--visible')
    if wait_verify:
        cmd += ['--wait-verify', str(int(wait_verify))]
    try:
        r = subprocess.run(cmd, cwd=YXER_DIR, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        out = (r.stdout or b'').decode('utf-8', 'replace')
        lines = [x for x in out.splitlines() if x.strip().startswith('{')]
        if not lines:
            return {'ok': False, 'error': '抓取无输出：' + (r.stderr or b'').decode('utf-8', 'replace')[:160]}
        d = json.loads(lines[-1])
        d['accountId'] = acc
        return d
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': '打开浏览器超时（%d 秒）' % timeout}
    except Exception as e:
        return {'ok': False, 'error': '抓取失败：' + str(e)[:160]}


def _download_media(url, referer='https://www.xiaohongshu.com/'):
    try:
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                          '(KHTML, like Gecko) Chrome/126.0 Safari/537.36',
            'Referer': referer,
        })
        data = urllib.request.urlopen(req, timeout=180).read()
        if len(data) < 20000:
            return '', '文件过小（%d 字节）' % len(data)
        d = os.path.join(AI_OUT, 'src_media')
        if not os.path.isdir(d):
            os.makedirs(d)
        fp = os.path.join(d, 'xhs_%d.mp4' % int(time.time() * 1000))
        with open(fp, 'wb') as f:
            f.write(data)
        return fp, ''
    except Exception as e:
        return '', str(e)[:140]


def logged_transcript(req):
    """用已登录的小红书账号浏览器取内容：有视频就下载转写，没视频就返回正文"""
    url = str((req or {}).get('url') or '').strip()
    if not url:
        return {'ok': False, 'error': '缺少链接'}
    visible = bool((req or {}).get('visible'))
    wait_verify = int((req or {}).get('waitVerify') or 0)
    f = _logged_fetch(url, (req or {}).get('accountId'), visible=visible,
                      wait_verify=wait_verify, timeout=300 + wait_verify)
    if not f.get('ok'):
        return {'ok': False, 'blocked': True, 'error': f.get('error') or '已登录账号也打不开这条'}
    vids = [v for v in (f.get('videos') or []) if v.startswith('http')]
    title = (f.get('title') or '').replace(' - 小红书', '').strip()
    if vids:
        fp, err = _download_media(vids[0])
        if fp:
            r = _local_transcribe(fp)
            if r.get('ok'):
                r['title'] = title or r.get('title') or ''
                r['source'] = url
                r['via'] = 'logged-browser'
                return r
            return {'ok': False, 'error': '视频下载成功但转写失败：' + (r.get('error') or '')[:120]}
        # 下载失败就把页面正文给他，并说明原因
        txt = (f.get('text') or '').strip()
        if len(txt) >= 60:
            return {'ok': True, 'mode': 'note', 'title': title, 'transcript': txt[:4000],
                    'chars': len(txt), 'warnings': ['视频下载失败（' + err + '），已填页面文字'],
                    'proofread': False, 'via': 'logged-browser'}
        return {'ok': False, 'error': '视频地址拿到了但下载失败：' + err}
    txt = (f.get('text') or '').strip()
    if len(txt) >= 60 and '页面不见了' not in (f.get('title') or ''):
        return {'ok': True, 'mode': 'note', 'title': title, 'transcript': txt[:4000],
                'chars': len(txt), 'proofread': False,
                'warnings': ['这条没有视频，已填页面文字'], 'via': 'logged-browser'}
    return {'ok': False, 'blocked': True,
            'error': '已登录账号打开也被拦（可能是链接 token 与你的会话绑定，或账号需安全验证）'}


def _logged_worker(job_id, req):
    try:
        r = logged_transcript(req)
    except Exception as e:
        r = {'ok': False, 'error': '登录态抓取异常：' + str(e)[:180]}
    with _EXTRACT_LOCK:
        j = _EXTRACT_JOBS.get(job_id) or {}
        j['status'] = 'done' if (r or {}).get('ok') else 'error'
        j['result'] = r
        j['finishedAt'] = time.time()
        _EXTRACT_JOBS[job_id] = j


def logged_start(req):
    job_id = 'lg%x' % int(time.time() * 1000)
    with _EXTRACT_LOCK:
        _EXTRACT_JOBS[job_id] = {'id': job_id, 'url': (req or {}).get('url') or '',
                                 'status': 'running', 'createdAt': time.time(), 'result': None}
    threading.Thread(target=_logged_worker, args=(job_id, req or {}), daemon=True).start()
    return {'ok': True, 'jobId': job_id, 'status': 'running'}


def _chrome_worker(job_id, url):
    script = os.path.join(YXER_DIR, 'chrome_profile_fetch.js')
    try:
        if not os.path.isfile(script):
            r = {'ok': False, 'error': 'chrome 抓取脚本缺失'}
        else:
            pr = subprocess.run([_node_exe(), script, url], cwd=YXER_DIR, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=420,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            lines = [x for x in (pr.stdout or b'').decode('utf-8', 'replace').splitlines()
                     if x.strip().startswith('{')]
            d = json.loads(lines[-1]) if lines else {}
            if not d.get('ok'):
                r = {'ok': False, 'blocked': True,
                     'error': d.get('reason') or '用你的 Chrome 也没打开这条'}
            else:
                vids = [v for v in (d.get('videos') or []) if v.startswith('http')]
                title = (d.get('title') or '').replace(' - 小红书', '').strip()
                if vids:
                    fp, err = _download_media(vids[0])
                    if fp:
                        r = _local_transcribe(fp)
                        r['title'] = title
                        r['via'] = 'chrome-profile'
                    else:
                        body = (d.get('text') or '').strip()
                        r = ({'ok': True, 'mode': 'note', 'title': title, 'transcript': body[:4000],
                              'chars': len(body), 'proofread': False,
                              'warnings': ['视频下载失败（' + err + '），已填页面文字'],
                              'via': 'chrome-profile'} if len(body) >= 60
                             else {'ok': False, 'error': '视频下载失败：' + err})
                else:
                    body = (d.get('text') or '').strip()
                    r = ({'ok': True, 'mode': 'note', 'title': title, 'transcript': body[:4000],
                          'chars': len(body), 'proofread': False,
                          'warnings': ['这条没有视频，已填页面文字'], 'via': 'chrome-profile'}
                         if len(body) >= 60 else {'ok': False, 'error': '页面没读到内容'})
    except Exception as e:
        r = {'ok': False, 'error': 'Chrome 抓取异常：' + str(e)[:160]}
    with _EXTRACT_LOCK:
        j = _EXTRACT_JOBS.get(job_id) or {}
        j['status'] = 'done' if (r or {}).get('ok') else 'error'
        j['result'] = r
        j['finishedAt'] = time.time()
        _EXTRACT_JOBS[job_id] = j


def chrome_start(req):
    url = str((req or {}).get('url') or '').strip()
    if not url:
        return {'ok': False, 'error': '缺少链接'}
    job_id = 'ch%x' % int(time.time() * 1000)
    with _EXTRACT_LOCK:
        _EXTRACT_JOBS[job_id] = {'id': job_id, 'url': url, 'status': 'running',
                                 'createdAt': time.time(), 'result': None}
    threading.Thread(target=_chrome_worker, args=(job_id, url), daemon=True).start()
    return {'ok': True, 'jobId': job_id, 'status': 'running'}


def _manual_worker(job_id, url, wait_sec):
    script = os.path.join(YXER_DIR, 'manual_login_fetch.js')
    try:
        if not os.path.isfile(script):
            r = {'ok': False, 'error': '手动登录脚本缺失'}
        else:
            pr = subprocess.Popen([_node_exe(), script, url, str(wait_sec)], cwd=YXER_DIR,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, encoding='utf-8', errors='replace',
                                  creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            d = {}
            last = time.time()
            while True:
                line = pr.stdout.readline()
                if not line:
                    if pr.poll() is not None:
                        break
                    if time.time() - last > wait_sec + 240:
                        pr.kill()
                        break
                    time.sleep(0.2)
                    continue
                last = time.time()
                line = line.strip()
                if not line.startswith('{'):
                    continue
                try:
                    j = json.loads(line)
                except Exception:
                    continue
                if 'stage' in j:
                    with _EXTRACT_LOCK:
                        cur = _EXTRACT_JOBS.get(job_id) or {}
                        cur['stage'] = j.get('stage')
                        cur['hint'] = j.get('hint') or ''
                        _EXTRACT_JOBS[job_id] = cur
                else:
                    d = j
            try:
                pr.wait(timeout=30)
            except Exception:
                pass
            if not d:
                r = {'ok': False, 'error': '窗口脚本无结果（可能被关闭）'}
            elif not d.get('ok'):
                r = {'ok': False, 'blocked': True,
                     'error': d.get('reason') or '登录后仍没读到内容',
                     'loggedIn': bool(d.get('loggedIn'))}
            else:
                vids = [v for v in (d.get('videos') or []) if v.startswith('http')]
                title = (d.get('title') or '').replace(' - 小红书', '').strip()
                if vids:
                    fp, err = _download_media(vids[0])
                    if fp:
                        r = _local_transcribe(fp)
                        r['title'] = title
                        r['via'] = 'manual-login'
                    else:
                        body = (d.get('text') or '').strip()
                        r = ({'ok': True, 'mode': 'note', 'title': title, 'transcript': body[:4000],
                              'chars': len(body), 'proofread': False,
                              'warnings': ['视频下载失败（' + err + '），已填页面文字'], 'via': 'manual-login'}
                             if len(body) >= 60 else {'ok': False, 'error': '视频下载失败：' + err})
                else:
                    body = (d.get('text') or '').strip()
                    r = ({'ok': True, 'mode': 'note', 'title': title, 'transcript': body[:4000],
                          'chars': len(body), 'proofread': False,
                          'warnings': ['这条没有视频，已填页面文字'], 'via': 'manual-login'}
                         if len(body) >= 60 else {'ok': False, 'error': '页面没读到内容'})
    except subprocess.TimeoutExpired:
        r = {'ok': False, 'error': '等待登录超时'}
    except Exception as e:
        r = {'ok': False, 'error': '窗口抓取异常：' + str(e)[:160]}
    with _EXTRACT_LOCK:
        j = _EXTRACT_JOBS.get(job_id) or {}
        j['status'] = 'done' if (r or {}).get('ok') else 'error'
        j['result'] = r
        j['finishedAt'] = time.time()
        _EXTRACT_JOBS[job_id] = j


def manual_start(req):
    url = str((req or {}).get('url') or '').strip()
    if not url:
        return {'ok': False, 'error': '缺少链接'}
    wait_sec = max(30, min(600, int((req or {}).get('wait') or 180)))
    job_id = 'mn%x' % int(time.time() * 1000)
    with _EXTRACT_LOCK:
        _EXTRACT_JOBS[job_id] = {'id': job_id, 'url': url, 'status': 'running',
                                 'createdAt': time.time(), 'result': None,
                                 'stage': 'opening', 'hint': '正在打开浏览器窗口…'}
    threading.Thread(target=_manual_worker, args=(job_id, url, wait_sec), daemon=True).start()
    return {'ok': True, 'jobId': job_id, 'status': 'running', 'wait': wait_sec}


PY_PW = r'python'


PF_CN = {'xiaohongshu': u'小红书', 'douyin': u'抖音', 'channels': u'视频号',
         'wechat_mp': u'公众号', 'zhihu': u'知乎'}


def _pd_stats():
    """私域量：优先今日实时查询结果；没有就退到最近一天有记录的数据，并标明日期。

    数据源：~/Documents/查询私域量/
      _MMDD_results.json      当日查询结果（含 sum）
      _feishu_records_<date>.json  每日飞书记录（每条含 私域量）
    """
    base = os.path.join(os.path.expanduser('~'), 'Documents', u'查询私域量')
    out = {'date': '', 'latest': None, 'd7': None, 'queriedAt': '',
           'isToday': False, 'days': 0}
    try:
        import datetime as _dt
        today = _dt.date.today()

        def from_results(day):
            fp = os.path.join(base, '_%s_results.json' % day.strftime('%m%d'))
            if not os.path.isfile(fp):
                return None, ''
            with io.open(fp, encoding='utf-8') as f:
                d = json.load(f)
            if str(d.get('sum') or '').strip() == '':
                return None, ''
            return int(d.get('sum') or 0), (d.get('queriedAt') or '')[11:16]

        def from_feishu(day):
            fp = os.path.join(base, '_feishu_records_%s.json' % day.strftime('%Y-%m-%d'))
            if not os.path.isfile(fp):
                return None
            with io.open(fp, encoding='utf-8') as f:
                rs = (json.load(f) or {}).get('create_records') or []
            return sum(int(r.get(u'私域量') or 0) for r in rs)

        # 1) 今日实时
        v, qt = from_results(today)
        if v is not None:
            out.update({'date': today.strftime('%Y-%m-%d'), 'latest': v,
                        'queriedAt': qt, 'isToday': True})
        else:
            # 2) 退到最近一天有记录的（最多回看 14 天）
            for i in range(1, 15):
                day = today - _dt.timedelta(days=i)
                v2, qt2 = from_results(day)
                if v2 is None:
                    v2 = from_feishu(day)
                if v2 is not None:
                    out.update({'date': day.strftime('%Y-%m-%d'), 'latest': v2,
                                'queriedAt': qt2, 'isToday': False})
                    break

        # 3) 近 7 日：今天用实时查询，历史一律用飞书记录（两套口径不混算）
        total, got = 0, 0
        for i in range(7):
            day = today - _dt.timedelta(days=i)
            if i == 0:
                v3, _ = from_results(day)
                if v3 is None:
                    v3 = from_feishu(day)
            else:
                v3 = from_feishu(day)
            if v3 is not None:
                total += v3
                got += 1
        out['d7'] = total if got else None
        out['days'] = got
    except Exception as e:
        out['error'] = str(e)[:80]
    return out


def _dash_data_dirs():
    """看板数据目录候选：仓库内置优先，兼容开发机的外部 ql-dashboard。"""
    cands = [os.path.join(BASE, 'dashboard', 'data'),
             os.path.join(os.path.dirname(BASE), 'ql-dashboard', 'data')]
    return [d for d in cands if os.path.isdir(d)]


def _daily_mtime(date_str):
    """某个日期快照文件的修改时间（用于「数据截至」显示）。找不到就返回当前时间。"""
    if not date_str:
        return ''
    for d in _dash_data_dirs():
        fp = os.path.join(d, 'daily', date_str + '.json')
        if os.path.isfile(fp):
            return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(fp)))
    # 退一步：index.json 的时间
    for d in _dash_data_dirs():
        fp = os.path.join(d, 'index.json')
        if os.path.isfile(fp):
            return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(os.path.getmtime(fp)))
    return ''


def _daily_series(n=30):
    """读最近的每日快照。

    顺序：dashboard/data/daily/*.json → 外部 ql-dashboard/data/daily/*.json
         → 都没有就用 dashboard/data/index.json 里的 days（build_data 已汇总过）
    这样「首页」和「数据看板」读的是同一份数据，不会一个有一个没有。
    """
    files = []
    for d in _dash_data_dirs():
        dd = os.path.join(d, 'daily')
        if not os.path.isdir(dd):
            continue
        got = sorted([f for f in os.listdir(dd)
                      if re.match(r'^\d{4}-\d{2}-\d{2}\.json$', f)])[-n:]
        if got:
            files = [(dd, f) for f in got]
            break
    if files:
        out = []
        for dd, f in files:
            try:
                with io.open(os.path.join(dd, f), encoding='utf-8') as fh:
                    out.append(json.load(fh))
            except Exception:
                continue
        if out:
            return out
    # 回退：直接从汇总好的 index.json 取 days
    for d in _dash_data_dirs():
        fp = os.path.join(d, 'index.json')
        if os.path.isfile(fp):
            try:
                with io.open(fp, encoding='utf-8') as fh:
                    return (json.load(fh).get('days') or [])[-n:]
            except Exception:
                continue
    return []


PUB_LOG = os.path.join(BASE, 'data', 'pub_log.json')


def _pkg_spec(root, pkg_date):
    """今日发布包的分组明细 json。

    2026-12-14 事故：这里原来硬编码 _daily/today.json。那份文件停在 12-11 08:36，
    首页卡片就把三天前的 4 条标题当成「今日发布包」（显示「4 篇 · 08:53 生成」），
    而当天真正同步进草稿箱的是 today_1214.json 里的 6 条 —— 用户看到的
    「这里没有同步更新」就是这个原因。发布包按日期分目录存，明细必须跟着日期走。

    查找顺序（都要求 spec['date'] 与发布包日期一致，避免拿错）：
      ① today_<MMDD>.json —— 正常路径，一次命中；
      ② _daily 下任意 today*.json（按 mtime 倒序）—— 兼容 today4 / *_backup 这类历史命名；
      ③ 都对不上时退回第一份能读的（宁可少显示，也不假装那天有内容）。
    """
    daily = os.path.join(root, '_daily')
    if not pkg_date or not os.path.isdir(daily):
        return {}
    md = pkg_date[5:7] + pkg_date[8:10]
    cands = []
    fp = os.path.join(daily, 'today_%s.json' % md)
    if os.path.isfile(fp):
        cands.append(fp)
    try:
        rest = []
        for fn in os.listdir(daily):
            low = fn.lower()
            if not low.startswith('today') or not low.endswith('.json'):
                continue
            p = os.path.join(daily, fn)
            rest.append((os.path.getmtime(p), p))
        rest.sort(reverse=True)
        cands += [p for _, p in rest if p not in cands]
    except Exception:
        pass
    first = {}
    for p in cands:
        try:
            with io.open(p, encoding='utf-8') as f:
                spec = json.load(f)
        except Exception:
            continue
        if not first:
            first = spec
        if (spec.get('date') or '') == pkg_date:
            return spec
    return first


def _pub_mark(kind, ok, n=0, note=''):
    """记一条同步结果，供首页卡片显示「xx:xx 已同步」。

    2026-12-14 之前代码里一处记录都没有（grep 只有两行注释），
    卡片只能显示「生成时间」，用户没法判断文章到底进没进草稿箱。
    只保留最近 60 条，文件很小。
    """
    try:
        rec = []
        if os.path.isfile(PUB_LOG):
            with io.open(PUB_LOG, encoding='utf-8') as f:
                rec = (json.load(f) or {}).get('items') or []
        rec.append({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'kind': kind,
                    'ok': bool(ok), 'n': int(n or 0), 'note': (note or '')[:120]})
        d = os.path.dirname(PUB_LOG)
        if d and not os.path.isdir(d):
            os.makedirs(d)
        with io.open(PUB_LOG, 'w', encoding='utf-8') as f:
            json.dump({'items': rec[-60:]}, f, ensure_ascii=False, indent=1)
        return True
    except Exception as e:
        log('[PUB] 同步记录写入失败：%s' % str(e)[:100])
        return False


def _pub_today(kind='wechat_multi'):
    """今天最后一次成功的同步记录（没有就返回 {}）。"""
    try:
        if not os.path.isfile(PUB_LOG):
            return {}
        with io.open(PUB_LOG, encoding='utf-8') as f:
            rec = (json.load(f) or {}).get('items') or []
    except Exception:
        return {}
    day = time.strftime('%Y-%m-%d')
    hits = [x for x in rec if x.get('kind') == kind and x.get('ok')
            and (x.get('at') or '').startswith(day)]
    return hits[-1] if hits else {}


def home_summary():
    """首页聚合：今日发布包 / 内容台账 / 看板数据（粉丝、发布量、私域量）。

    数据源优先级：data/daily 的每日文件（采集一落盘就跟着变）→ 失败回退 build_dashboard()。
    """
    root = os.path.dirname(BASE)
    today = time.strftime('%Y-%m-%d')
    out = {'ok': True, 'today': today, 'pkg': {}, 'content': {}, 'dash': {},
           'accounts': [], 'platforms': [], 'trend': [], 'posts': {}, 'private': {},
           'generatedAt': time.strftime('%Y-%m-%d %H:%M:%S')}

    # ---------- 1) 今日发布包 ----------
    try:
        pkg_root = os.path.join(root, u'公众号每日发布包')
        dates = []
        if os.path.isdir(pkg_root):
            dates = sorted([d for d in os.listdir(pkg_root)
                            if re.match(r'^\d{4}-\d{2}-\d{2}$', d)])
        latest = dates[-1] if dates else ''
        url = ''
        built_at = ''
        if latest:
            name = u'公众号每日发布包-%s.html' % latest
            fp_html = os.path.join(pkg_root, latest, name)
            if os.path.isfile(fp_html):
                url = '/out/pkg/%s/%s' % (latest, urllib.parse.quote(name))
                built_at = time.strftime('%m-%d %H:%M', time.localtime(os.path.getmtime(fp_html)))
        groups = []
        # 明细必须跟着发布包日期走（原来写死 today.json，停更就会把旧内容当今日）
        spec = _pkg_spec(root, latest)
        for acc in ((spec or {}).get('accounts') or []):
            items = [{'title': (it.get('title') or '')[:60], 'sec': it.get('sec') or ''}
                     for it in (acc.get('items') or [])]
            groups.append({'name': acc.get('account') or '', 'count': len(items), 'items': items})
        syn = _pub_today('wechat_multi') if latest == today else {}
        out['pkg'] = {'date': latest, 'isToday': latest == today, 'url': url,
                      'builtAt': built_at, 'count': len(dates), 'groups': groups,
                      'total': sum(g['count'] for g in groups),
                      'specDate': (spec or {}).get('date') or '',
                      'syncedAt': (syn.get('at') or '')[11:16],
                      'syncedCount': syn.get('n') or 0}
    except Exception as e:
        out['pkg'] = {'error': str(e)[:80]}

    # ---------- 2) 内容台账 ----------
    days = _daily_series(30)
    try:
        import datetime as _dt2
        today_d = _dt2.date.today()
        month = today[:7]
        items = []
        if os.path.isfile(CLOG):
            with io.open(CLOG, encoding='utf-8') as f:
                items = (json.load(f) or {}).get('items') or []
        cur = [x for x in items if (x.get('publishAt') or '').startswith(month)]
        # 近 7 天发布：优先用每日采集里的作品（带阅读量），台账只做兜底
        anchor = today_d
        pool = {}
        for day in days[-9:]:
            for a in (day.get('accounts') or []):
                for c in (a.get('contents') or []):
                    pt = (c.get('publishTime') or '')[:10]
                    if not pt:
                        continue
                    key = str(c.get('id') or (pt + (c.get('title') or '')))
                    v = int(c.get('views') or 0)
                    eng = (int(c.get('likes') or 0) + int(c.get('comments') or 0)
                           + int(c.get('collects') or 0) + int(c.get('shares') or 0))
                    fol = int(c.get('follows') or 0)
                    if key not in pool or v > pool[key]['views']:
                        pool[key] = {
                            'title': (c.get('title') or '')[:60],
                            'platform': PF_CN.get(a.get('platform'), a.get('platform') or ''),
                            'account': a.get('accountName') or '',
                            'publishAt': pt,
                            'views': v,
                            'eng': eng,
                            'follows': fol,
                        }
        if pool:
            adates = sorted({v['publishAt'] for v in pool.values()})
            if adates and adates[-1] < today_d.isoformat():
                try:
                    anchor = _dt2.date.fromisoformat(adates[-1])
                except Exception:
                    anchor = today_d
        win_start = (anchor - _dt2.timedelta(days=6)).isoformat()
        win_end = anchor.isoformat()
        sel = [v for v in pool.values() if win_start <= v['publishAt'] <= win_end]
        if not sel:
            # 兜底：用台账
            sel = [{'title': (x.get('title') or '')[:60],
                    'platform': PF_CN.get(x.get('platform'), x.get('platform') or ''),
                    'account': '',
                    'publishAt': (x.get('publishAt') or '')[:10],
                    'views': int((x.get('metrics') or {}).get('views') or 0)}
                   for x in items if win_start <= (x.get('publishAt') or '')[:10] <= win_end]
        sel.sort(key=lambda x: (-x['views'], x['publishAt']))
        out['content'] = {
            'month': month, 'posts': len(cur),
            'topics': len({x.get('topic') for x in cur if x.get('topic')}),
            'all': len(items),
            'windowStart': win_start, 'windowEnd': win_end, 'windowCount': len(sel),
            'source': '采集' if pool else '台账',
            'recent': sel[:8],
        }
        # 互动率最高 / 涨粉最多（近 7 天作品，阅读 <100 的样本不参与，避免虚高）
        best_e, best_f = None, None
        for v in pool.values():
            c = v.get('metrics') or v
            views = int(v.get('views') or 0)
            eng = int(v.get('eng') or 0)
            fol = int(v.get('follows') or 0)
            if views >= 100 and eng > 0:
                rate = eng * 100.0 / views
                if best_e is None or rate > best_e['rate']:
                    best_e = {'title': v['title'], 'platform': v['platform'],
                              'rate': round(rate, 1), 'views': views, 'eng': eng}
            if fol > 0 and (best_f is None or fol > best_f['follows']):
                best_f = {'title': v['title'], 'platform': v['platform'], 'follows': fol, 'views': views}
        out['topEngage'] = best_e
        out['topFollow'] = best_f
    except Exception as e:
        out['content'] = {'error': str(e)[:80]}

    # ---------- 3) 看板：粉丝 / 发布量 / 私域量 ----------
    if not days:
        try:
            d = build_dashboard() or {}
            days = d.get('raw') or []
        except Exception:
            days = []
    try:
        if days:
            last = days[-1]
            accs = last.get('accounts') or []
            fans = sum(int(a.get('fansTotal') or 0) for a in accs)
            net = sum(int(a.get('fansNet') or 0) for a in accs if a.get('fansNet') is not None)
            out['dash'] = {'latest': last.get('date') or '', 'accountCount': len(accs),
                           'platformCount': len({a.get('platform') for a in accs}),
                           'fans': fans, 'net': net,
                           'updatedAt': _daily_mtime(last.get('date') or '')}
            _spark = {}
            for _day in days[-7:]:
                for _a in (_day.get('accounts') or []):
                    _k = _a.get('accountId') or _a.get('accountName')
                    _spark.setdefault(_k, []).append(int(_a.get('fansTotal') or 0))
            out['accounts'] = [{'n': a.get('accountName') or '', 'p': PF_CN.get(a.get('platform'), a.get('platform') or ''),
                                'f': int(a.get('fansTotal') or 0),
                                'net': (None if a.get('fansNet') is None else int(a.get('fansNet'))),
                                'spark': _spark.get(a.get('accountId') or a.get('accountName'), [])}
                               for a in accs]
            # 平台分布
            pfs = {}
            _pspark = {}
            for _day in days[-7:]:
                for _a in (_day.get('accounts') or []):
                    _k = PF_CN.get(_a.get('platform'), _a.get('platform') or '')
                    _pspark.setdefault(_k, []).append(0)
            for a in accs:
                k = PF_CN.get(a.get('platform'), a.get('platform') or '')
                row = pfs.setdefault(k, {'p': k, 'f': 0, 'cnt': 0, 'net': 0})
                row['f'] += int(a.get('fansTotal') or 0)
                row['cnt'] += 1
                if a.get('fansNet') is not None:
                    row['net'] += int(a.get('fansNet') or 0)
            # 平台 7 日粉丝序列：同一天多个账号要相加，否则一天会被拆成多条
            _pday = {}
            for _day in days[-7:]:
                _agg = {}
                for _a in (_day.get('accounts') or []):
                    _k = PF_CN.get(_a.get('platform'), _a.get('platform') or '')
                    _agg[_k] = _agg.get(_k, 0) + int(_a.get('fansTotal') or 0)
                for _k, _v in _agg.items():
                    _pday.setdefault(_k, []).append(_v)
            tot = sum(v['f'] for v in pfs.values()) or 1
            out['platforms'] = sorted(
                [{'p': v['p'], 'f': v['f'], 'cnt': v['cnt'], 'net': v.get('net') or 0,
                  'share': round(v['f'] * 100.0 / tot, 1),
                  'spark': _pday.get(v['p'], [])}
                 for v in pfs.values()], key=lambda x: -x['f'])
            # 7 日粉丝趋势
            tr = []
            for day in days[-7:]:
                tr.append({'d': (day.get('date') or '')[5:],
                           'v': sum(int(a.get('fansTotal') or 0) for a in (day.get('accounts') or []))})
            out['trend'] = tr
            # 发布量
            def _posts(day):
                return sum(int(a.get('postCount') or 0) for a in (day.get('accounts') or []))
            out['posts'] = {'date': last.get('date') or '', 'latest': _posts(last),
                            'd7': sum(_posts(x) for x in days[-7:]),
                            'daily': [{'d': (x.get('date') or '')[5:], 'v': _posts(x)} for x in days[-30:]]}
            # 私域量（看板里只统计青亮本人名下）
            _pv = last.get('privateDomainTotal')
            out['private'] = {'date': last.get('date') or '',
                              'latest': (None if _pv is None else int(_pv)),
                              'd7': sum(int(x.get('privateDomainTotal') or 0) for x in days[-7:]),
                              'isToday': (last.get('date') or '') == today,
                              'daily': [int(x.get('privateDomainTotal') or 0) for x in days[-7:]],
                              'byPlatform': last.get('privateDomainByPlatform') or {}}
    except Exception as e:
        out['dash'] = {'error': str(e)[:80]}

    if not out.get('posts'):
        out['posts'] = {'date': '', 'latest': None, 'd7': None, 'daily': []}
    if not out.get('private'):
        out['private'] = {'date': '', 'latest': None, 'd7': None, 'isToday': False}
    return out


# ---------- 外部浏览器发布（走用户已登录的 Chrome / Edge） ----------
def _ext_pub_script():
    return os.path.join(YXER_DIR, 'publish_ext.py')


def _img_roots():
    """正文里的图片可能是相对路径，相对谁不一定：工作台目录、引擎目录、
    或者当天（最近几天）的发布包目录。都当候选根交给 publish_ext.py 去试。"""
    roots = [BASE, YXER_DIR]
    pkg = os.path.join(os.path.dirname(BASE), u'公众号每日发布包')
    try:
        names = []
        for n in os.listdir(pkg):
            parts = n.split('-')
            if len(parts) == 3 and all(p.isdigit() for p in parts):
                names.append(n)
        names.sort(reverse=True)
        for n in names[:5]:
            roots.append(os.path.join(pkg, n))
    except Exception:
        pass
    return roots


def pub_ext(task, payload, nick, original='0', dry_run=False, stop_before=False, timeout=900):
    """调 publish_ext.py：用 bsk 桥驱动用户自己的浏览器，不新起 profile、不用扫码。"""
    script = _ext_pub_script()
    if not os.path.isfile(script):
        return {'ok': False, 'error': '缺少 publish_ext.py'}
    tmp = os.path.join(BASE, 'data', '_extpub_%d.json' % int(time.time() * 1000))
    try:
        if task == 'wechat' and isinstance(payload, dict) and not payload.get('base_dirs'):
            payload = dict(payload, base_dirs=_img_roots())
        with io.open(tmp, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False)
        cmd = [PY_PW, script, '--task', task, '--json', tmp, '--nick', nick or '',
               '--original', str(original)]
        if dry_run:
            cmd.append('--dry-run')
        if stop_before:
            cmd.append('--stop-before')
        log('[EXT] %s nick=%s' % (task, nick))
        _env = dict(os.environ)
        _env['PYTHONIOENCODING'] = 'utf-8'
        _env['PYTHONUTF8'] = '1'
        pr = subprocess.run(cmd, cwd=YXER_DIR, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout, env=_env,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        out = (pr.stdout or b'').decode('utf-8', 'replace')
        err = (pr.stderr or b'').decode('utf-8', 'replace')
        for line in out.splitlines():
            if line.startswith('['):
                print('[EXT] ' + line, flush=True)
        lines = [x for x in out.splitlines() if x.strip().startswith('{')]
        if not lines:
            return {'ok': False, 'error': '发布脚本无输出：' + (err or out)[-200:]}
        d = json.loads(lines[-1])
        d['via'] = 'external'
        return d
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': '外部浏览器发布超时（%d 秒）' % timeout}
    except Exception as e:
        return {'ok': False, 'error': '%s: %s' % (type(e).__name__, str(e)[:160])}
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass


def _pub_accounts():
    try:
        with io.open(os.path.join(PUB_DIR, 'data', 'accounts.json'), encoding='utf-8') as f:
            return json.load(f) or []
    except Exception:
        return []


def pub_ext_dispatch(req):
    """内容发布改走外部浏览器：公众号文章、小红书图文。

    返回 None 表示这次请求交回原来的引擎处理（视频号、抖音、多账号批量等）。
    """
    ids = req.get('accountIds') or []
    content = req.get('content') or {}
    if len(ids) != 1 or not isinstance(content, dict):
        return None
    acc = next((a for a in _pub_accounts() if a.get('id') == ids[0]), None)
    if not acc:
        return None
    plat = acc.get('platform')
    nick = acc.get('nickname') or ''
    ctype = content.get('type') or 'article'
    opt = req.get('options') or {}

    if plat == 'wechat_mp' and ctype == 'article':
        html = content.get('html') or ''
        if not html:
            return {'ok': False, 'error': '正文是空的，没法发'}
        title = _mp_fit_title(content.get('title') or '')
        orig = '1' if (u'\u5706\u684c' in nick) else '0'
        return pub_ext('wechat', {'articles': [{'title': title, 'html': html}], 'base_dir': BASE},
                       nick, original=orig)

    if plat == 'xiaohongshu' and ctype == 'image':
        imgs = []
        for x in (content.get('images') or []):
            fp = str(x or '')
            if not fp:
                continue
            if not os.path.isabs(fp):
                fp = os.path.normpath(os.path.join(BASE, fp.replace('\\', '/')))
            imgs.append(fp)
        if not imgs:
            return {'ok': False, 'error': '没有图片，没法发小红书'}
        return pub_ext('xhs', {'title': content.get('title') or '', 'desc': content.get('desc') or '',
                               'tags': content.get('tags') or [], 'images': imgs},
                       nick, stop_before=bool(opt.get('stopBeforePublish')))

    if plat == 'channels' and ctype == 'video':
        video = str(content.get('video') or '')
        if not video:
            return {'ok': False, 'error': '没有视频文件'}
        if not os.path.isabs(video):
            video = os.path.normpath(os.path.join(BASE, video.replace('\\', '/')))
        if not os.path.isfile(video):
            return {'ok': False, 'error': '视频文件不存在：%s' % video}
        return pub_ext('sph', {'title': content.get('title') or '',
                               'desc': content.get('desc') or '',
                               'tags': content.get('tags') or [],
                               'video': video},
                       nick, stop_before=bool(opt.get('stopBeforePublish')), timeout=1800)

    return None


_PW_STATE = {'ok': None, 'installed_at': 0.0}


def _pw_ready():
    """兜底引擎的解释器（PY_PW）里有没有 playwright。

    2026-12-14 / 2026-12-18 两次事故：WorkBuddy 的 python 3.13.12 环境里
    playwright 会静默消失（环境更新后被清掉），同步按钮走到兜底引擎时
    子进程 import 就崩，前端只看到「脚本无输出：... ModuleNotFoundError:
    No module named 'playwright'」——对用户是天书。

    2026-12-18 修：以前把探测结果（True）永久缓存在进程里，服务不重启就
    一直以为依赖还在；环境被清后每次直接跳过检查、次次崩。改成每次发布
    都重新探测（几十毫秒），缺了自动补装一次（同进程最多每 10 分钟试装
    一次，避免每次点击都等 pip）。
    """
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

    def _probe():
        try:
            pr = subprocess.run([PY_PW, '-c', 'import playwright'],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=90, creationflags=flags)
            return pr.returncode == 0
        except Exception:
            return False

    if _probe():
        _PW_STATE['ok'] = True
        return True
    now = time.time()
    if now - float(_PW_STATE.get('installed_at') or 0) < 600:
        _PW_STATE['ok'] = False
        return False  # 10 分钟内刚装过还是不行，别反复等 pip
    _PW_STATE['installed_at'] = now
    log('[PUB] 兜底引擎缺少 playwright，尝试自动补装')
    try:
        subprocess.run([PY_PW, '-m', 'pip', 'install', '--disable-pip-version-check',
                        '--no-warn-script-location', 'playwright'],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=600, creationflags=flags)
    except Exception as e:
        log('[PUB] playwright 自动补装异常：%s' % str(e)[:120])
    _PW_STATE['ok'] = _probe()
    log('[PUB] playwright 补装结果：%s' % ('可用' if _PW_STATE['ok'] else '仍不可用'))
    return _PW_STATE['ok']


def _mp_original(acc, nick):
    """公众号原创声明开关：默认只在示例学术号（AHP）标原创（'1'）。

    示例教育号（JXY）走的是转载/情报，一律 '0'（不标原创）。
    这里先按账号名判死，再看 id，避免哪天 id 变了又误标。
    """
    tag = ((acc or '') + '|' + (nick or ''))
    if u'\u6559\u80b2\u5b66\u82d1' in tag or 'jxy' in tag.lower():
        return '0'
    low = tag.lower()
    return '1' if ('ahp' in low or u'\u5706\u684c' in tag) else '0'


INLINE_IMG_DIR = os.path.join(BASE, 'data', '_sync_inline')


def _extract_data_imgs(arts):
    """把正文里 base64 内嵌图落成磁盘文件并标 data-local（大牛论文写作 HTML 用）。

    publish_ext.prep_files 遇到 src="data:..." 直接跳过，不落盘就传不进公众号图床，
    同步出来的草稿正文会缺图。落盘后 prep_files 按 data-local 拷贝、上传、换 cdn。
    返回落盘张数。
    """
    n = [0]

    def repl(m):
        tag = m.group(0)
        sm = re.search(r'src=["\']data:image/([a-zA-Z0-9.+-]+);base64,([^"\']+)["\']', tag, re.I)
        if not sm:
            return tag
        ext = {'jpeg': 'jpg', 'jpg': 'jpg', 'png': 'png', 'gif': 'gif', 'webp': 'webp'}.get(sm.group(1).lower(), 'jpg')
        try:
            raw = base64.b64decode(sm.group(2))
        except Exception:
            return tag
        h = hashlib.md5(raw).hexdigest()[:16]
        fp = os.path.join(INLINE_IMG_DIR, 'inl_' + h + '.' + ext)
        try:
            if not os.path.isdir(INLINE_IMG_DIR):
                os.makedirs(INLINE_IMG_DIR)
            if not os.path.isfile(fp):
                with open(fp, 'wb') as f:
                    f.write(raw)
        except Exception:
            return tag
        n[0] += 1
        tag = re.sub(r'\sdata-local=["\'][^"\']*["\']', '', tag)
        return tag.replace('<img', '<img data-local="' + fp.replace('\\', '/') + '"', 1)

    for a in arts:
        h = a.get('html') or ''
        if 'data:image/' in h:
            a['html'] = re.sub(r'<img\b[^>]*>', repl, h, flags=re.I)
    return n[0]


def pub_wechat_multi(acc, arts, base_dir='', preview=False, nickname=''):
    """公众号多图文一步到位：只走外部浏览器（用户自己登录的 Chrome / Edge）。

    2026-12-29 用户明确要求「直接调用外部浏览器」：不再退回本机独立 profile 引擎
    （那条路登录态过期会弹「扫码」，和用户浏览器是两套登录态，且用户已多次拒绝）。
    外部浏览器没开时 publish_ext.py 会自动把它打开再等扩展连上。
    """
    try:
        _nick = nickname or ''
        if not _nick:
            for a in _pub_accounts():
                if a.get('id') == acc:
                    _nick = a.get('nickname') or ''
                    break
        # 示例教育号恒为 0（转载），示例学术号才标原创；判定集中在 _mp_original()
        _orig = _mp_original(acc, _nick)
        _ext = pub_ext('wechat', {'articles': arts, 'base_dir': base_dir or ''},
                       _nick, original=_orig)
        if not _ext.get('ok'):
            err = str(_ext.get('error') or '外部浏览器同步失败')
            err = err.replace('请在那个浏览器里登录后重试', '请在浏览器里登录后再点一次同步')
            err = err.replace('已连接的浏览器里没有登录', '外部浏览器里没有登录')
            _ext['error'] = err
        _ext['via'] = 'external'
        return _ext
    except Exception as e:
        return {'ok': False, 'error': '%s: %s' % (type(e).__name__, str(e)[:160])}


def xhs_borrow():
    """借用用户 Chrome 的小红书登录态（需先退出 Chrome），存到工具里长期复用"""
    script = os.path.join(YXER_DIR, 'export_chrome_cookies.js')
    if not os.path.isfile(script):
        return {'ok': False, 'error': '导出脚本缺失'}
    try:
        d = {'ok': False, 'reason': '无输出'}
        for br in ('chrome', 'edge'):
            pr = subprocess.run([_node_exe(), script, br], cwd=YXER_DIR, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=180,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            out = (pr.stdout or b'').decode('utf-8', 'replace')
            err = (pr.stderr or b'').decode('utf-8', 'replace')
            lines = [x for x in out.splitlines() if x.strip().startswith('{')]
            got = {}
            if lines:
                try:
                    got = json.loads(lines[-1])
                except Exception:
                    got = {}
            if not got:
                # node 起不来（PATH 里没有 node）或脚本崩了：把真实原因带回去，别只说"无输出"
                why = (err.strip().splitlines() or ['无输出'])[-1][:160] if not pr.returncode == 0 or err.strip() else '无输出'
                got = {'ok': False, 'reason': why, 'nodeRc': pr.returncode}
            if got.get('ok') and got.get('hasSession'):
                d = got
                d['browser'] = br
                break
            if got.get('ok') and not d.get('ok'):
                d = got
                d['browser'] = br
            elif not d.get('ok') and got.get('reason') and d.get('reason') in ('', '无输出'):
                d = got
                d['browser'] = br
        if d.get('ok'):
            log('[AI] 借用 Chrome 登录态成功：%s 条 cookie' % d.get('count'))
        if d.get('cookie'):
            chk = xhs_check_login(d.get('cookie'))
            d['loginCheck'] = chk
            if not chk.get('ok'):
                d['warning'] = '这份 cookie 没通过登录校验（可能是失效会话），请先在浏览器里登录小红书再借用'
                log('[AI] 借用到的 cookie 未通过登录校验：%s' % str(chk.get('error'))[:80])
            else:
                log('[AI] 借用登录态成功，账号：%s' % (chk.get('nickname') or '?'))
                try:
                    with io.open(XHS_COOKIE_FILE, 'w', encoding='utf-8') as f:
                        json.dump({'cookie': d.get('cookie'), 'nickname': chk.get('nickname') or '',
                                   'at': time.strftime('%Y-%m-%d %H:%M:%S')},
                                  f, ensure_ascii=False)
                except Exception:
                    pass
        return d
    except subprocess.TimeoutExpired:
        return {'ok': False, 'reason': '导出超时（Chrome 可能还开着）'}
    except Exception as e:
        return {'ok': False, 'reason': str(e)[:160]}


XHS_COOKIE_FILE = os.path.join(BASE, 'data', 'xhs_cookie.json')


def xhs_load_cookie():
    try:
        with io.open(XHS_COOKIE_FILE, encoding='utf-8') as f:
            d = json.load(f) or {}
        return str(d.get('cookie') or '')
    except Exception:
        return ''


def xhs_check_login(cookie):
    """用接口确认这份 cookie 到底是哪个号（防止把失效会话当登录态）"""
    try:
        import requests
        from xhshow import Xhshow
    except Exception as e:
        return {'ok': False, 'error': '依赖缺失：' + str(e)[:80]}
    uri = '/api/sns/web/v2/user/me'
    try:
        hdr = dict(Xhshow().sign_headers_post(uri=uri, cookies=cookie, payload={}) or {})
    except Exception as e:
        return {'ok': False, 'error': '签名失败：' + str(e)[:80]}
    hdr.update({'Cookie': cookie, 'Content-Type': 'application/json;charset=UTF-8',
                'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                               '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'),
                'Referer': 'https://www.xiaohongshu.com/', 'Origin': 'https://www.xiaohongshu.com'})
    try:
        r = requests.get('https://edith.xiaohongshu.com' + uri, headers=hdr, timeout=20)
        j = r.json()
    except Exception as e:
        return {'ok': False, 'error': '请求失败：' + str(e)[:100]}
    if str(j.get('code')) != '0':
        return {'ok': False, 'api_code': j.get('code'), 'error': str(j.get('msg'))[:80]}
    d = j.get('data') or {}
    return {'ok': True, 'nickname': d.get('nickname') or d.get('name') or '',
            'userId': d.get('user_id') or d.get('red_id') or ''}


def xhs_api_note(url):
    """用 xhshow 签名 + 已保存的小红书 cookie 直接调 feed 接口（不打开浏览器，最稳）"""
    cookie = xhs_load_cookie()
    if not cookie:
        return {'ok': False, 'stage': 'no_cookie', 'error': '还没借用登录态'}
    try:
        import urllib.parse as _up
        import requests
        from xhshow import Xhshow
    except Exception as e:
        return {'ok': False, 'error': '缺少签名依赖：' + str(e)[:80]}
    u = _up.urlparse(url)
    q = _up.parse_qs(u.query)
    nid = u.path.rstrip('/').split('/')[-1]
    token = (q.get('xsec_token') or [''])[0]
    src = (q.get('xsec_source') or ['pc_user'])[0]
    payload = {'source_note_id': nid, 'image_formats': ['jpg', 'webp', 'avif'],
               'extra': {'need_body_topic': '1'}, 'xsec_source': src, 'xsec_token': token}
    uri = '/api/sns/web/v1/feed'
    try:
        hdr = dict(Xhshow().sign_headers_post(uri=uri, cookies=cookie, payload=payload) or {})
    except Exception as e:
        return {'ok': False, 'error': '签名失败：' + str(e)[:100]}
    hdr.update({'Cookie': cookie, 'Content-Type': 'application/json;charset=UTF-8',
                'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                               '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'),
                'Referer': 'https://www.xiaohongshu.com/', 'Origin': 'https://www.xiaohongshu.com'})
    try:
        r = requests.post('https://edith.xiaohongshu.com' + uri, json=payload, headers=hdr, timeout=30)
        j = r.json()
    except Exception as e:
        return {'ok': False, 'error': '接口请求失败：' + str(e)[:120]}
    if str(j.get('code')) != '0':
        return {'ok': False, 'api_code': j.get('code'),
                'error': '接口返回 ' + str(j.get('code')) + '：' + str(j.get('msg'))[:60]}
    items = (j.get('data') or {}).get('items') or []
    if not items:
        return {'ok': False, 'error': '接口没有返回笔记内容'}
    note = items[0].get('note_card') or {}
    title = (note.get('title') or '').strip()
    desc = (note.get('desc') or '').strip()
    vids = []
    video = note.get('video') or {}
    if video:
        stream = ((video.get('media') or {}).get('stream') or {})
        for codec in ('h264', 'h265', 'av1'):
            for s in (stream.get(codec) or []):
                u2 = s.get('master_url') or s.get('backup_urls', [None])[0]
                if u2:
                    vids.append(u2)
                    break
            if vids:
                break
    imgs = []
    for im in (note.get('image_list') or []):
        u3 = im.get('url_default') or im.get('url') or ''
        if u3:
            imgs.append(u3)
    return {'ok': True, 'noteId': nid, 'title': title, 'desc': desc,
            'type': note.get('type') or ('video' if vids else 'normal'),
            'videos': vids[:3], 'images': imgs[:9], 'api': 'feed'}


def hub_transcript(req):
    """Transcript-only path: deep fetch -> ASR block -> strict proofread.

    Accuracy rules: text comes from real audio; proofread may only fix
    homophones/punctuation; if numbers or length drift it is discarded.
    """
    url = (req.get('url') or '').strip()
    if not url:
        return {'ok': False, 'error': '\u7f3a\u5c11\u94fe\u63a5'}
    # 小红书优先走签名接口（不打开浏览器，最快最稳）
    if 'xiaohongshu.com' in url or 'xhslink.com' in url:
        api = xhs_api_note(url)
        if api.get('ok'):
            title = (api.get('title') or '').strip()
            if api.get('videos'):
                fp, err = _download_media(api['videos'][0])
                if fp:
                    r = _local_transcribe(fp)
                    if r.get('ok'):
                        r['title'] = title or r.get('title') or ''
                        r['source'] = url
                        r['via'] = 'xhs-api'
                        return r
            body = (api.get('desc') or '').strip()
            if len(body) >= 40:
                return {'ok': True, 'title': title, 'transcript': body[:4000], 'raw': body,
                        'chars': len(body), 'mode': 'note', 'platform': 'xhs',
                        'proofread': False, 'via': 'xhs-api',
                        'warnings': ['这条没有视频口播，已填笔记正文'],
                        'source': url}
        # 接口读不到时，自动用已登录的小红书账号浏览器打开（静默，不需要用户点按钮）
        try:
            lg = logged_transcript({'url': url, 'visible': False})
            if lg.get('ok'):
                lg['via'] = 'xhs-logged-browser'
                return lg
            _lg_err = lg.get('error') or ''
        except Exception as _e:
            _lg_err = str(_e)[:100]
        # 已登录浏览器也读不到：继续走通用抓取，最终仍失败会带上原因
    if HUB is None:
        return {'ok': False, 'error': 'hub module unavailable'}
    f = HUB.fetch(url)
    if not f.get('ok'):
        return {'ok': False, 'error': f.get('error') or '\u6293\u53d6\u5931\u8d25',
                'blocked': bool(f.get('blocked')), 'appOnly': bool(f.get('appOnly')),
                'platform': f.get('platform') or '', 'source': url}
    text = f.get('text') or ''
    raw = _pick_transcript(text)
    deep = f.get('deep') or ''
    title = f.get('title') or (req.get('title') or '')
    if not raw:
        # 没有口播音轨时，退一步给「公开可见的文字」，并明确标注不是口播（不编造）
        body = (text or '').strip()
        _blk = ('当前笔记暂时无法浏览', '网络存在风险', '请切换可靠网络', '安全限制', '访问频次异常')
        _blocked = any(b in body for b in _blk) or any(b in (title or '') for b in _blk)
        if _blocked:
            return {'ok': False, 'blocked': True,
                    'error': '平台限制读取这条内容（页面提示风控/无法浏览），任何抓取方式都拿不到；'
                             '换个网络或过一会儿再试，或改用抖音/视频号链接',
                    'deep': deep, 'source': url}
        if len(body) >= 60:
            cleaned = re.sub(r'\n{3,}', '\n\n', body).strip()
            return {'ok': True, 'title': title, 'transcript': cleaned[:4000],
                    'raw': cleaned, 'chars': len(cleaned), 'mode': 'note',
                    'platform': f.get('platform') or '', 'deep': deep,
                    'warnings': ['这条没有视频口播，下面是笔记正文/公开可见文字（未做改写）'],
                    'proofread': False, 'source': url}
        return {'ok': False,
                'error': '\u8fd9\u6761\u6ca1\u6709\u8bc6\u522b\u5230\u4eba\u58f0\u53e3\u64ad',
                'hint': '\u53ef\u80fd\u662f\u56fe\u6587\u7b14\u8bb0\u3001\u7eaf\u97f3\u4e50\u6216\u65e0\u4eba\u58f0\u89c6\u9891\uff1b\u5df2\u5c1d\u8bd5\uff1a' + (deep or '\u57fa\u7840\u6293\u53d6'),
                'deep': deep, 'source': url}
    clean = re.sub(r'[ \t\u3000]+', ' ', raw)
    clean = re.sub(r'\n{3,}', '\n\n', clean).strip()
    clean, term_fixes = _align_title_terms(title, clean)
    warnings = _asr_warnings(clean)

    proof, changes, uncertain = '', [], []
    changes = list(term_fixes)
    tx = HUB.texts()
    if len(clean) >= 40:
        proof, extra_warn = _proofread_sentences(clean, title, tx, warnings)
        if proof:
            proof, extra_fixes = _align_title_terms(title, proof)
            changes = list(dict.fromkeys(changes + extra_fixes))[:12]
            if proof == clean:
                warnings.append('校对未发现需要修改的地方')

    final = proof or clean
    return {'ok': True, 'title': title, 'transcript': final, 'raw': clean,
            'chars': len(final), 'platform': f.get('platform') or '',
            'deep': deep, 'changes': changes, 'uncertain': uncertain,
            'warnings': warnings, 'proofread': bool(proof), 'source': url}


def hub_insight(req):
    period = (req.get('period') or '').strip()
    if not re.match(r'^20\d{2}(-\d{2})?$', period):
        period = time.strftime('%Y-%m')
    review = {}
    if os.path.isfile(os.path.join(RDIR, period + '.json')):
        try:
            with io.open(os.path.join(RDIR, period + '.json'), encoding='utf-8') as f:
                review = json.load(f)
        except Exception:
            review = {}
    posts = []
    if os.path.isfile(CLOG):
        try:
            with io.open(CLOG, encoding='utf-8') as f:
                d = json.load(f)
            posts = [x for x in d.get('items', []) if (x.get('publishAt') or '').startswith(period)]
        except Exception:
            posts = []
    lines = ['统计期：' + period, '', '数据汇总：']
    lines.append(json.dumps(review.get('totals') or {}, ensure_ascii=False)[:1200])
    for row in (review.get('accounts') or review.get('platforms') or [])[:12]:
        lines.append(json.dumps(row, ensure_ascii=False)[:500])
    lines.append('')
    lines.append('当月文章（标题 / 平台 / 阅读 / 互动）：')
    for p in posts[:60]:
        mt = p.get('metrics') or {}
        lines.append('- %s | %s | %s | %s' % (p.get('title'), p.get('platformName') or p.get('platform'),
                                              mt.get('views'), mt.get('likes')))
    brief = (HUB.texts() if HUB is not None else {}).get('insight_prompt', '')
    report = call_llm(brief + '\n'.join(lines)[:14000], 2000, temperature=0.35)
    saved = HUB.save({'title': period + ' 运营复盘', 'text': report, 'source': '',
                      'kind': 'insight', 'platform': 'insight', 'tags': [period]}, ) if HUB is not None else None
    return {'ok': True, 'report': report, 'period': period, 'saved': saved}


def fetch_github(url):
    m = re.match(r'https?://github\.com/([^/?#]+)/([^/?#]+)', url)
    if not m:
        return ''
    owner, repo = m.group(1), m.group(2)
    parts = []
    try:
        api = 'https://api.github.com/repos/%s/%s' % (owner, repo)
        req = urllib.request.Request(api, headers={'User-Agent': 'Mozilla/5.0',
                                                   'Accept': 'application/vnd.github+json'})
        j = json.loads(urllib.request.urlopen(req, timeout=20).read().decode('utf-8', 'replace'))
        parts.append('repo: %s\ndescription: %s\nstars: %s\nlanguage: %s\ntopics: %s' % (
            j.get('full_name'), j.get('description'), j.get('stargazers_count'),
            j.get('language'), ', '.join(j.get('topics') or [])))
    except Exception:
        pass
    for br in ('main', 'master'):
        try:
            raw_url = 'https://raw.githubusercontent.com/%s/%s/%s/README.md' % (owner, repo, br)
            req = urllib.request.Request(raw_url, headers={'User-Agent': 'Mozilla/5.0'})
            rd = urllib.request.urlopen(req, timeout=20).read().decode('utf-8', 'replace')
            if rd.strip():
                parts.append(rd[:4000])
                break
        except Exception:
            continue
    return '\n\n'.join(parts)


def fetch_url_text(url):
    gh = fetch_github(url)
    if gh.strip():
        return re.sub(r'\s+', ' ', gh).strip()[:6000]
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'})
    raw = urllib.request.urlopen(req, timeout=25).read()
    try:
        page = raw.decode('utf-8')
    except Exception:
        page = raw.decode('gbk', 'replace')
    page = re.sub(r'(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>', ' ', page)
    page = re.sub(r'(?s)<[^>]+>', ' ', page)
    page = htmlmod.unescape(page)
    return re.sub(r'\s+', ' ', page).strip()


CARD_THEME_CACHE = {}


def _cards_dir(cid):
    d = os.path.join(CARD_ROOT, cid)
    if not os.path.isdir(d):
        os.makedirs(d)
    return d


def pick_theme(text):
    c = CFG.get('cards') or {}
    m = c.get('autoTheme') or {}
    t = text or ''
    if re.search(u'\u8bba\u6587|\u79d1\u7814|\u6587\u732e|\u5b66\u672f|AI|Skill|\u5de5\u5177|\u6a21\u578b', t):
        return m.get('edu') or 'sky'
    if re.search(u'\u62db\u8058|\u653f\u7b56|\u7533\u62a5|\u622a\u6b62|\u516c\u544a|\u540d\u989d', t):
        return m.get('hire') or 'sakura'
    return m.get('default') or 'notes'


def fallback_cards(text):
    t = re.sub(r'\s+', ' ', text or '').strip()
    sents = re.findall(u'[^\u3002\uff01\uff1f!?\uff1b;]+[\u3002\uff01\uff1f!?\uff1b;]?', t) or [t]
    title = (sents[0] or t)[:20].strip()
    pages, buf = [], ''
    for one in sents:
        if len(buf) + len(one) > 160 and buf:
            pages.append({'title': '', 'blocks': [{'type': 'p', 'text': buf.strip()}]})
            buf = one
        else:
            buf += one
    if buf.strip():
        pages.append({'title': '', 'blocks': [{'type': 'p', 'text': buf.strip()}]})
    if not pages:
        pages = [{'title': '', 'blocks': [{'type': 'p', 'text': t or '-'}]}]
    return {'title': title or t[:20], 'tag': '', 'summary': '',
            'word_count': str(len(t)), 'highlight': [], 'pages': pages}


def plain_cards(text):
    """原文直排：只按段落/句子分页，不删字、不改写、不合并段落。

    用户要求「生成图时不要修改和压缩文字」，所以默认走这里，
    不再让模型重整文案（模型会删装饰符、并段、改写小标题）。
    """
    raw = (text or '').replace('\r\n', '\n').replace('\r', '\n')
    lines = [x.strip() for x in raw.split('\n')]
    lines = [x for x in lines if x]
    if not lines:
        lines = [' ']
    pages, cur, cur_len = [], [], 0

    def flush():
        nonlocal cur, cur_len
        if cur:
            pages.append({'title': '', 'blocks': [{'type': 'p', 'text': x} for x in cur]})
            cur, cur_len = [], 0

    for line in lines:
        # 单行太长才按句切（只切不改，句子顺序与标点原样保留）
        chunks = [line]
        if len(line) > 180:
            chunks = re.findall(u'[^\u3002\uff01\uff1f!?\uff1b;]+[\u3002\uff01\uff1f!?\uff1b;]?', line) or [line]
            chunks = [c for c in chunks if c]
        for ch in chunks:
            if cur_len + len(ch) > 170 and cur:
                flush()
            cur.append(ch)
            cur_len += len(ch)
    flush()
    if not pages:
        pages = [{'title': '', 'blocks': [{'type': 'p', 'text': lines[0]}]}]
    # 标题取第一句，优先在标点处收尾，避免把半句硬切成「…等到写论」
    first = lines[0]
    mt = re.match(u'^(.{4,22}?[\\u3002\\uff01\\uff1f\\uff1b\\uff0c,.!?;])', first)
    title = mt.group(1) if mt else first[:20]
    title = title.rstrip(u'，、, ')
    return {'title': title, 'tag': '', 'summary': '',
            'word_count': str(len(re.sub(r'\s+', '', raw))),
            'highlight': [], 'pages': pages}


def structure_cards(text):
    c = CFG.get('cards') or {}
    prompt = c['promptHead'].replace('{text}', _pre_split(text)[:6000])
    txt = call_llm(prompt, int(c.get('maxTokens', 3000)), temperature=0.25)
    try:
        d = parse_json_loose(txt)
        if isinstance(d, dict) and d.get('pages'):
            return d
    except Exception as e:
        log('[WARN] cards json parse failed: %s' % str(e)[:100])
    # repair attempt: keep the outermost {...}
    try:
        raw = (txt or '').strip()
        i, j = raw.find('{'), raw.rfind('}')
        if i >= 0 and j > i:
            d = json.loads(raw[i:j + 1])
            if isinstance(d, dict) and d.get('pages'):
                log('cards json repaired')
                return d
    except Exception:
        pass
    log('[WARN] cards fallback to plain layout')
    return fallback_cards(text)


def render_cards(cid, data, theme):
    c = CFG.get('cards') or {}
    d = _cards_dir(cid)
    jp = os.path.join(d, 'content.json')
    with io.open(jp, 'w', encoding='utf-8') as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=1))
    outd = os.path.join(d, theme)
    if not os.path.isdir(outd):
        os.makedirs(outd)
    script = c.get('skillScript')
    if not script or not os.path.isfile(script):
        raise RuntimeError('carousel skill script not found: %s' % script)
    py = c.get('python') or _child_python()
    cmd = [py, script, '--input', jp, '--out', outd, '--theme', theme,
           '--scale', str(c.get('scale', 2))]
    if c.get('noVerify', True):
        cmd.append('--no-verify')
    rc, ob, eb = run_child(cmd, timeout=300)
    if rc != 0:
        msg = (eb or ob).decode('utf-8', 'replace')
        log('[WARN] cards render rc=%s py=%s cwd=%s out=%s err=%s' % (
            rc, py, os.getcwd(), outd, msg[-200:].replace('\n', ' ')))
        raise RuntimeError('render failed: ' + (msg[-300:] or ('rc=%s' % rc)))
    files = [f for f in os.listdir(outd) if f.lower().endswith('.png')]
    files.sort(key=lambda x: (0 if x == 'cover.png' else 1, x))
    imgs = ['/out/cards/%s/%s/%s' % (cid, theme, f) for f in files]
    if not imgs:
        raise RuntimeError('no images produced')
    return imgs


CN_NUM = u'\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341'
PUNCT = u' \t\r\n:,.!?;-\u3000\u3001\u3002\uff1a\uff0c\uff01\uff1f\uff1b\u2014\uff08\uff09()\u201c\u201d\u2018\u2019'


def _norm_block(s):
    t = str(s or '').strip()
    i = 0
    while i < len(t) and (t[i].isdigit() or t[i] in CN_NUM):
        i += 1
    if i > 0:
        rest = t[i:]
        if rest[:1] and rest[0] in u'\u3001\u3002.\uff1a:\uff09),\uff0c':
            t = rest[1:]
    out = []
    for ch in t:
        if ch in PUNCT:
            continue
        out.append(ch)
    return ''.join(out)


def sanitize_cards(data):
    """Remove duplicated cover/summary text so the same paragraph never renders twice."""
    pages = data.get('pages') or []
    summary = data.get('summary') or ''
    ns = _norm_block(summary)
    out = []
    for pg in pages:
        title = pg.get('title') or ''
        nt = _norm_block(title)
        keep = []
        seen = set()
        gt = _norm_block(data.get('title'))
        for b in (pg.get('blocks') or []):
            t = b.get('text') or ''
            items = b.get('items') or []
            nb = _norm_block(t) if t else _norm_block(''.join([str(x) for x in items]))
            if not nb:
                continue
            if nb == nt or nb == ns:
                continue
            if nt and nb.startswith(nt):
                continue
            if gt and nb.startswith(gt) and len(nb) < len(gt) + 40:
                continue
            if nb in seen:
                continue
            seen.add(nb)
            keep.append(b)
        if not keep and len(pg.get('blocks') or []) == 1:
            keep = pg.get('blocks')
        pg['blocks'] = keep
        if keep:
            out.append(pg)
    data['pages'] = out
    # the cover renders summary separately: drop it when it just repeats the title
    # or the first block (otherwise the same sentence shows twice on the cover)
    if ns:
        gt = _norm_block(data.get('title'))
        first = ''
        if out and out[0].get('blocks'):
            b0 = out[0]['blocks'][0]
            first = _norm_block(b0.get('text') or ''.join([str(x) for x in (b0.get('items') or [])]))
        if ns == gt or ns == first:
            data['summary'] = ''
    return data


# ---------- card text tidy: drop decoration, re-flow paragraphs ----------
DECOR_DASH = re.compile(u'[\u2014\u2500\u2501\u2015]{2,}')
DECOR_LINE = re.compile(u'[-*=_~]{3,}')
DECOR_MARK = re.compile(u'[\u00b7\u2022\u25cf\u25c6\u25a0\u203b\u2605\u2606\u258c\u258d]')
TIDY_STRIP = re.compile(u'^[\\s\\-\u00b7\u2022*\\u3001]+')


def _break_points(t):
    t = DECOR_DASH.sub(u'\n', t)
    t = DECOR_LINE.sub(u'\n', t)
    t = re.sub(u'[ \\t]*[\u00b7\u2022]\\s*', u'\n', t)
    # inline dash bullets: "foo - bar - baz" -> one item per line
    t = re.sub(u'(?<=[^\n\\s])\\s+[-\u2013]\\s+', u'\n', t)
    # "改前：... 改后：..." -> keep the two examples on separate lines
    t = re.sub(u'(?<=[\u3002\uff1b\uff1a])[ \\t]*(?=\u6539[\u524d\u540e][：:])', u'\n', t)
    t = re.sub(u'(?<=[^\n])(?=[0-9]{1,2}[.\uff0e\u3001]\\s)', u'\n', t)
    t = re.sub(u'(?<=[^\n])(?=\uff08[0-9]{1,2}\uff09)', u'\n', t)
    return t


def _pre_split(text):
    """Surface the original structure to the model: decoration -> line breaks."""
    t = str(text or '').replace(u'\r', u'')
    t = _break_points(t)
    lines = [x.strip() for x in t.split(u'\n')]
    return u'\n'.join([x for x in lines if x])


def _tidy_text(s):
    t = str(s or '')
    t = _break_points(t)
    t = DECOR_MARK.sub(u'', t)
    t = re.sub(u'[ \\t]{2,}', u' ', t)
    lines = [TIDY_STRIP.sub(u'', x).strip() for x in t.split(u'\n')]
    return u'\n'.join([x for x in lines if x])


def _split_long(text, limit=140):
    """Split an over-long paragraph on sentence boundaries (never rewrites words)."""
    text = (text or '').strip()
    if len(text) <= limit:
        return [text] if text else []
    parts = re.split(u'(?<=[\u3002\uff01\uff1f\uff1b])', text)
    out, cur = [], u''
    for p in parts:
        if not p:
            continue
        if cur and len(cur) + len(p) > limit:
            out.append(cur)
            cur = p
        else:
            cur += p
    if cur:
        out.append(cur)
    return [x.strip() for x in out if x.strip()]


CN_HEAD = re.compile(u'^[\u4e00\u4e8c\u4e09\u56db\u4e94\u516d\u4e03\u516b\u4e5d\u5341]{1,3}\u3001')
NUM_HEAD = re.compile(u'^[0-9]{1,2}[.\uff0e\u3001]\\s*')


def _num_head_split(seg):
    """'2. 去机械排比 找出文中所有...' -> ('2. 去机械排比', '找出文中所有...')"""
    m = NUM_HEAD.match(seg)
    if not m:
        return '', ''
    rest = seg[m.end():]
    sp = rest.find(u' ')
    if sp < 2 or len(rest) - sp < 6:
        return '', ''
    head = seg[:m.end() + sp].strip()
    if len(head) > 24:
        return '', ''
    return head, rest[sp:].strip()


def tidy_cards(data):
    """Clean decoration marks and re-flow paragraphs after structuring."""
    if not isinstance(data, dict):
        return data
    data['title'] = re.sub(u'\\s+[\u4e00-\u9fff]$', '',
                           _tidy_text(data.get('title')).replace(u'\n', u' '))
    data['summary'] = _tidy_text(data.get('summary')).replace(u'\n', u' ')
    pages = []
    for pg in (data.get('pages') or []):
        if pg.get('title'):
            pg['title'] = _tidy_text(pg['title']).replace(u'\n', u' ')
        nb = []
        for b in (pg.get('blocks') or []):
            bt = b.get('type') or 'p'
            if bt == 'p':
                txt = _tidy_text(b.get('text'))
                for line in txt.split(u'\n'):
                    for seg in _split_long(line):
                        if CN_HEAD.match(seg) and len(seg) <= 16:
                            nb.append({'type': 'h', 'text': seg})
                            continue
                        head, body = _num_head_split(seg)
                        if head:
                            nb.append({'type': 'p', 'text': head})
                            if body:
                                for sub in _split_long(body):
                                    nb.append({'type': 'p', 'text': sub})
                            continue
                        nb.append({'type': 'p', 'text': seg})
                continue
            if bt in ('bullets', 'numbered'):
                its = [_tidy_text(x) for x in (b.get('items') or [])]
                its = [x.replace(u'\n', u' ') for x in its if x]
                if its:
                    nb.append({'type': bt, 'items': its})
                continue
            if b.get('text'):
                b['text'] = _tidy_text(b['text']).replace(u'\n', u' ')
            if b.get('text') or b.get('items'):
                nb.append(b)
        pg['blocks'] = nb
        if nb:
            pages.append(pg)
    if pages:
        data['pages'] = pages
    return data


QUOTE_THEMES = {
    'notes': {'bg': (255, 253, 240), 'ink': (28, 28, 30), 'muted': (150, 145, 130),
              'accent': (255, 196, 0), 'tag_bg': (255, 244, 204), 'tag_text': (100, 85, 40)},
    'mint': {'bg': (232, 247, 238), 'ink': (30, 35, 38), 'muted': (120, 130, 125),
             'accent': (74, 168, 125), 'tag_bg': (211, 237, 222), 'tag_text': (48, 90, 70)},
    'sky': {'bg': (240, 246, 253), 'ink': (27, 42, 65), 'muted': (120, 133, 150),
            'accent': (74, 134, 204), 'tag_bg': (219, 233, 250), 'tag_text': (42, 74, 112)},
    'sakura': {'bg': (255, 240, 245), 'ink': (40, 30, 35), 'muted': (150, 130, 135),
               'accent': (255, 133, 162), 'tag_bg': (255, 222, 233), 'tag_text': (110, 65, 80)},
    'lavender': {'bg': (245, 240, 255), 'ink': (35, 30, 45), 'muted': (135, 125, 145),
                 'accent': (153, 119, 255), 'tag_bg': (232, 222, 255), 'tag_text': (75, 55, 120)},
    'cream': {'bg': (252, 248, 242), 'ink': (45, 40, 35), 'muted': (150, 140, 128),
              'accent': (196, 150, 96), 'tag_bg': (240, 230, 216), 'tag_text': (110, 85, 55)},
    'white': {'bg': (255, 255, 255), 'ink': (25, 25, 27), 'muted': (140, 140, 145),
              'accent': (60, 60, 65), 'tag_bg': (240, 240, 242), 'tag_text': (70, 70, 75)},
}

QUOTE_W, QUOTE_H = 1080, 1440
QUOTE_MARGIN = 110
QUOTE_FONT_CANDIDATES = [
    'C:/Windows/Fonts/simkai.ttf',
    'C:/Windows/Fonts/simsun.ttc',
    'C:/Windows/Fonts/msyh.ttc',
    'C:/Windows/Fonts/msyhbd.ttc',
]


def _quote_font(size):
    from PIL import ImageFont
    for p in QUOTE_FONT_CANDIDATES:
        if os.path.isfile(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap_cjk(draw, text, font, max_w):
    lines, cur = [], ''
    for ch in text:
        if ch == '\n':
            lines.append(cur)
            cur = ''
            continue
        trial = cur + ch
        if draw.textlength(trial, font=font) > max_w and cur:
            lines.append(cur)
            cur = ch
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _split_sentences(text, limit=4):
    raw = re.sub(r'[ \t\r]+', ' ', (text or '').replace('\u3000', ' ')).strip()
    parts = re.findall(u'[^\\u3002\\uff01\\uff1f!?\\uff1b;\\n]+[\\u3002\\uff01\\uff1f!?\\uff1b;]?', raw)
    parts = [p.strip() for p in parts if p.strip()]
    if not parts:
        parts = [raw]
    if len(parts) <= limit:
        return parts
    # merge into at most `limit` groups
    per = max(1, int(round(len(parts) / float(limit))))
    out = []
    for i in range(0, len(parts), per):
        out.append(''.join(parts[i:i + per]).strip())
    return out[:limit]


def render_quote_cards(title, text, tag, theme, out_dir):
    """Punchline cards for short copy: one sentence per 3:4 card, big type, no article chrome."""
    from PIL import Image, ImageDraw
    st = QUOTE_THEMES.get(theme) or QUOTE_THEMES['notes']
    os.makedirs(out_dir, exist_ok=True)
    sents = _split_sentences(text, 4)
    files = []
    total = len(sents)
    for i, sent in enumerate(sents):
        img = Image.new('RGB', (QUOTE_W, QUOTE_H), st['bg'])
        d = ImageDraw.Draw(img)
        # layout block
        if tag:
            d.rectangle([QUOTE_MARGIN, 92, QUOTE_MARGIN + 26, 118], fill=st['accent'])
            tf = _quote_font(30)
            d.text((QUOTE_MARGIN + 42, 88), tag, font=tf, fill=st['muted'])
        # layout block
        if total > 1:
            pf = _quote_font(28)
            txt = '%02d / %02d' % (i + 1, total)
            d.text((QUOTE_W - QUOTE_MARGIN - d.textlength(txt, font=pf), QUOTE_H - 132), txt,
                   font=pf, fill=st['muted'])
        # layout block
        max_w = QUOTE_W - QUOTE_MARGIN * 2
        avail_h = QUOTE_H - 460
        size = 122
        lines, lh = [], 0
        while size >= 52:
            f = _quote_font(size)
            lines = _wrap_cjk(d, sent, f, max_w)
            lh = int(size * 1.5)
            if len(lines) * lh <= avail_h:
                break
            size -= 6
        f = _quote_font(size)
        lines = _wrap_cjk(d, sent, f, max_w)
        lh = int(size * 1.5)
        block_h = len(lines) * lh
        y = int((QUOTE_H - block_h) / 2) + 20
        # layout block
        qf = _quote_font(int(size * 1.6))
        d.text((QUOTE_MARGIN - 8, y - int(size * 1.25)), u'\u201c', font=qf, fill=st['accent'])
        for ln in lines:
            d.text((QUOTE_MARGIN, y), ln, font=f, fill=st['ink'])
            y += lh
        # layout block
        d.rectangle([QUOTE_MARGIN, QUOTE_H - 200, QUOTE_W - QUOTE_MARGIN, QUOTE_H - 198],
                    fill=st['tag_bg'])
        name = 'cover.png' if total == 1 else ('quote_%02d.png' % (i + 1))
        img.save(os.path.join(out_dir, name))
        files.append(name)
    return files


def _card_py():
    c = CFG.get('cards') or {}
    return c.get('python') or _child_python()


def measure_pages(cid, data, theme):
    """Run the skill's own pagination probe and return [(pct, is_last), ...]."""
    d = _cards_dir(cid)
    jp = os.path.join(d, '_preview.json')
    with io.open(jp, 'w', encoding='utf-8') as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=1))
    c = CFG.get('cards') or {}
    script = os.path.join(os.path.dirname(c.get('skillScript') or ''), 'preview_pages.py')
    if not os.path.isfile(script):
        return []
    env = dict(os.environ)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    cmd = [_card_py(), script, '--input', jp, '--theme', theme]
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=180, env=env)
        out = (r.stdout or b'').decode('utf-8', 'replace')
    except Exception as e:
        log('[WARN] preview failed: %s' % str(e)[:100])
        return []
    fills = []
    for line in out.splitlines():
        m = re.search(u'\\u7b2c\\s*(\\d+)\\s*\\u5f20\\s+([0-9.]+)%', line)
        if not m:
            continue
        pct = float(m.group(2))
        is_last = (u'\\u672b\\u9875' in line)
        fills.append((pct, is_last))
    if fills:
        fills[-1] = (fills[-1][0], True)
    return fills


def _page_weight(pg):
    n = len(_norm_block(pg.get('title') or ''))
    for b in pg.get('blocks') or []:
        n += len(_norm_block(b.get('text') or ''.join([str(x) for x in (b.get('items') or [])])))
    return max(1, n)


def _group_pages(pages, k):
    """Split pages into k consecutive groups with balanced character weight."""
    n = len(pages)
    if k >= n:
        return [[p] for p in pages]
    total = sum(_page_weight(p) for p in pages)
    target = total / float(k)
    groups, cur, acc = [], [], 0
    for i, pg in enumerate(pages):
        cur.append(pg)
        acc += _page_weight(pg)
        left_pages = n - i - 1
        left_groups = k - len(groups) - 1
        if left_groups <= 0:
            continue
        if acc >= target * (len(groups) + 1) * 0.55 and left_pages >= left_groups:
            groups.append(cur)
            cur = []
            acc = 0
    if cur:
        groups.append(cur)
    while len(groups) > k:
        groups[-2].extend(groups[-1])
        groups.pop()
    return groups


def _apply_groups(pages, groups):
    for pg in pages:
        pg['break_after'] = False
    for g in groups[:-1]:
        if g:
            g[-1]['break_after'] = True


def _fill_ok(fills, min_fill, min_last):
    pcts = [f[0] for f in (fills or [])]
    if not pcts:
        return False
    prequel = pcts[:-1] if len(pcts) > 1 else pcts
    if prequel and any(p < min_fill for p in prequel):
        return False
    if len(pcts) > 1 and pcts[-1] < min_last:
        return False
    return True


def optimize_pages(cid, data, theme, min_fill=78.0, min_last=30.0):
    """Pick the page split with the best fill profile, using the skill's own probe.

    Preferred plan: drop every forced break and let the skill paginate by real
    element height (self-adaptive, always fills each screen). Only when that
    profile is bad do we fall back to enumerating grouped page splits.
    """
    pages = data.get('pages') or []
    if len(pages) <= 1:
        fills = measure_pages(cid, data, theme)
        return data, fills
    for pg in pages:
        pg['break_after'] = False
    fills0 = measure_pages(cid, data, theme)
    if _fill_ok(fills0, min_fill, min_last):
        log('cards auto-flow ok: %d pages %s' % (len(fills0), [round(f[0], 1) for f in fills0]))
        return data, fills0
    best_groups = None
    best_fills = []
    best_score = None
    for k in range(len(pages), 0, -1):
        groups = _group_pages(pages, k)
        _apply_groups(pages, groups)
        fills = measure_pages(cid, data, theme)
        if not fills:
            continue
        pcts = [f[0] for f in fills]
        prequel = pcts[:-1] if len(pcts) > 1 else pcts
        last = pcts[-1] if pcts else 0
        score = 0.0
        if prequel and all(p >= min_fill for p in prequel):
            score += 100
        else:
            score += (min(prequel) if prequel else 100)
        if len(pcts) == 1 or last >= min_last:
            score += 50
        else:
            score -= 60
        if best_score is None or score > best_score:
            best_score = score
            best_groups = groups
            best_fills = fills
        if score >= 150:
            break
    if best_groups:
        _apply_groups(pages, best_groups)
    return data, best_fills


def cards_reuse(req):
    """把历史记录里的套图重新取出来：完整原文 + 本地图片路径，供发布页图文直接使用。"""
    cid = (req.get('cid') or '').strip()
    if not re.match(r'^[A-Za-z0-9_-]{6,40}$', cid or ''):
        raise RuntimeError('记录编号不对')
    d = os.path.join(CARD_ROOT, cid)
    if not os.path.isdir(d):
        raise RuntimeError('这套图的文件已被清理，请重新生成一套')
    text = ''
    sp = os.path.join(d, 'source.txt')
    if os.path.isfile(sp):
        with io.open(sp, 'r', encoding='utf-8') as f:
            text = f.read()
    title = ''
    try:
        cj = json.loads(io.open(os.path.join(d, 'content.json'), encoding='utf-8').read())
        title = (cj.get('title') or '').strip()
    except Exception:
        pass
    if not title and text.strip():
        title = text.strip().split('\n')[0][:20]
    subs = sorted([x for x in os.listdir(d) if os.path.isdir(os.path.join(d, x))])
    theme = (req.get('theme') or '').strip()
    if theme not in subs:
        theme = subs[0] if subs else ''
    tdir = os.path.join(d, theme)
    files = []
    if os.path.isdir(tdir):
        files = [f for f in os.listdir(tdir) if f.lower().endswith('.png')]
        files.sort(key=lambda x: (0 if x == 'cover.png' else 1, x))
    paths = [os.path.join(tdir, f) for f in files]
    return {'ok': True, 'cid': cid, 'theme': theme, 'title': title, 'text': text,
            'paths': paths,
            'imgs': ['/out/cards/%s/%s/%s' % (cid, theme, f) for f in files]}


def build_cards(req):
    c = CFG.get('cards') or {}
    text = (req.get('text') or '').strip()
    cid = (req.get('id') or '').strip()
    theme = (req.get('theme') or '').strip()
    themes = c.get('themes') or ['notes']
    if theme and theme not in themes:
        theme = ''
    plain = re.sub(r'\s+', '', text or '')
    d0 = None
    if not cid:
        if not text:
            raise RuntimeError('text is required')
        cid = hashlib.md5((text[:4000] + '|' + str(time.time())).encode('utf-8')).hexdigest()[:12]
        # 默认「原文直排」：只分页，不删字、不改写、不并段。
        # 想要模型重整版式时，在 config 的 cards.textMode 写 "llm" 再开。
        mode = (c.get('textMode') or 'verbatim').lower()
        data = None
        if mode == 'llm':
            got = structure_cards(text)
            if isinstance(got, dict) and got.get('pages'):
                data = tidy_cards(sanitize_cards(got))
                log('cards structured by llm')
        if not isinstance(data, dict) or not data.get('pages'):
            data = plain_cards(text)
            log('cards rendered verbatim (text untouched)')
        if not data.get('pages'):
            raise RuntimeError('empty pages after cleanup')
        if not data.get('title'):
            lines = [x.strip() for x in text.splitlines() if x.strip()]
            data['title'] = (lines[0] if lines else '')[:20]
        if not data.get('word_count'):
            data['word_count'] = str(len(plain))
        if not theme:
            theme = pick_theme(text)
        _cards_dir(cid)
        with io.open(os.path.join(_cards_dir(cid), 'source.txt'), 'w', encoding='utf-8') as f:
            f.write(text)
        with io.open(os.path.join(_cards_dir(cid), 'content.json'), 'w', encoding='utf-8') as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=1))
    else:
        d0 = _cards_dir(cid)
        jp = os.path.join(d0, 'content.json')
        if not os.path.isfile(jp):
            raise RuntimeError('unknown card id')
        with io.open(jp, encoding='utf-8') as f:
            data = json.load(f)
        sp = os.path.join(d0, 'source.txt')
        if os.path.isfile(sp):
            with io.open(sp, encoding='utf-8') as f:
                text = f.read()
        plain = re.sub(r'\s+', '', text or '')
        if not theme:
            theme = pick_theme(text)

    # follow the skill: measure fill rate first, merge empty pages, then render
    data, fills = optimize_pages(cid, data, theme)
    with io.open(os.path.join(_cards_dir(cid), 'content.json'), 'w', encoding='utf-8') as f:
        f.write(json.dumps(data, ensure_ascii=False, indent=1))

    imgs = render_cards(cid, data, theme)
    names = c.get('themeNames') or {}
    pcts = [round(f[0], 1) for f in fills]
    warn = ''
    if pcts:
        prequel = pcts[:-1] if len(pcts) > 1 else pcts
        low = [p for p in prequel if p < 78]
        if pcts and pcts[0] < 70:
            warn = 'cover-thin'
        elif low:
            warn = 'page-thin'
    if len(plain) < 120:
        warn = 'too-short'
    # 同时给出本地绝对路径：发布页「图文」要读文件上传，网页路径没法用
    paths = [os.path.join(_cards_dir(cid), theme, os.path.basename(u)) for u in imgs]
    return {'id': cid, 'theme': theme, 'themeName': names.get(theme) or theme,
            'mode': 'carousel', 'count': len(imgs), 'imgs': imgs, 'paths': paths,
            'title': data.get('title') or '', 'pages': len(data.get('pages') or []),
            'fills': pcts, 'warn': warn, 'ts': now_str()}

# ---------------- PROMO: real scan of local wcplusPro exports ----------------
def _pkey(t):
    n = ''.join(ch for ch in (t or '')
                if ('0' <= ch <= '9') or ('a' <= ch.lower() <= 'z')
                or u'\u4e00' <= ch <= u'\u9fff')
    return n[:10].lower()


def _fmt(tpl, **kw):
    s = tpl or ''
    for k, v in kw.items():
        s = s.replace('{%s}' % k, str(v))
    return s


def load_promo_scan(max_age=8 * 3600):
    cp = os.path.join(CACHE_DIR, 'promo_scan.json')

    def _read():
        try:
            with io.open(cp, encoding='utf-8') as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get('cands') is not None:
                return d
        except Exception:
            pass
        return None

    if os.path.isfile(cp):
        if max_age is None or (time.time() - os.path.getmtime(cp)) <= max_age:
            d = _read()
            if d is not None:
                return d
    script = os.path.join(BASE, 'promo_scan.py')
    if not os.path.isfile(script):
        return _read()
    try:
        env = dict(os.environ)
        env['PYTHONIOENCODING'] = 'utf-8'
        subprocess.run([_child_python(), script], cwd=BASE, env=env, timeout=300,
                       stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        log('[WARN] promo scan failed: %s' % str(e)[:200])
    return _read()


def _auto_promos(days=3):
    out = []
    root = os.path.join(os.path.dirname(BASE), '_daily')
    today = datetime.date.today()
    for i in range(days):
        d = (today - datetime.timedelta(days=i)).isoformat()
        fp = os.path.join(root, 'candidates_%s.json' % d)
        if not os.path.isfile(fp):
            continue
        try:
            js = json.load(io.open(fp, encoding='utf-8'))
        except Exception:
            continue
        # candidates_*.json 有两种形态：早期是 {"promo":{"recommend":{...}}}，后来改成顶层数组
        rec = {}
        if isinstance(js, dict):
            rec = ((js.get('promo') or {}).get('recommend') or {}) if isinstance(js.get('promo'), dict) else {}
        elif isinstance(js, list):
            for one in js:
                if isinstance(one, dict) and (one.get('col') == 'PROMO' or one.get('promo')):
                    rec = one.get('promo') if isinstance(one.get('promo'), dict) else one
                    break
        if isinstance(rec, dict) and rec.get('title'):
            rec['_day'] = d
            out.append(rec)
    return out


def build_promo_cands():
    p = CFG.get('promo') or {}
    scan = load_promo_scan() or {}
    rows = scan.get('cands') or []
    byk = {}
    for r in rows:
        byk.setdefault(_pkey(r.get('title')), r)

    picked, seen = [], set()

    def push(title, src, why, st=u'\u53ef\u505a', stt='ok'):
        k = _pkey(title)
        if not k or k in seen:
            return
        seen.add(k)
        picked.append({'t': title, 'st': st, 'stType': stt, 'src': src, 'why': why})

    limit = int(p.get('maxCands', 3) or 3)

    # 1) automation stage-1 conclusions (same source users trust)
    for rec in _auto_promos(3):
        t = rec.get('title')
        srow = byk.get(_pkey(t)) or {}
        if srow.get('today'):
            continue
        lastv = rec.get('latest_version') or srow.get('last') or ''
        imgs = len(rec.get('body_images') or []) or srow.get('imgs') or 0
        src = _fmt(p.get('autoSrc') or '', last=lastv,
                   rep=rec.get('repeats') or '', imgs=imgs)
        why = rec.get('why') or _fmt(p.get('whyTpl2') or '', all=srow.get('all') or '')
        push(t, src + (p.get('autoTag') or ''), why)

    # 2) local scan: unused campaigns still running
    for r in rows:
        if len(picked) >= limit:
            break
        if r.get('kind') != 'strong' or r.get('used'):
            continue
        src = _fmt(p.get('srcTpl') or '', all=r.get('all'), win=r.get('win'),
                   last=r.get('last'), imgs=r.get('imgs'), used=p.get('usedNew') or '')
        if r.get('same_brand'):
            src += _fmt(p.get('sameBrandTpl') or '',
                        dates=','.join(r['same_brand'][-2:]))
        why = _fmt(p.get('whyTpl') or '', all=r.get('all'), win=r.get('win'))
        push(r.get('title'), src, why)

    # 3) fallback: running but already used -> ask for a new angle
    if len(picked) < 2:
        for r in rows:
            if len(picked) >= limit:
                break
            if r.get('kind') != 'strong' or not r.get('used') or r.get('today'):
                continue
            src = _fmt(p.get('srcTpl') or '', all=r.get('all'), win=r.get('win'),
                       last=r.get('last'), imgs=r.get('imgs'),
                       used=_fmt(p.get('usedOld') or '',
                                 dates=','.join(r['used'][-2:])))
            push(r.get('title'), src, _fmt(p.get('whyTpl2') or '', all=r.get('all')))

    if not picked:
        picked.append({'t': p.get('emptyT') or '', 'st': u'\u5f85\u62c9\u53d6',
                       'stType': 'warn', 'src': '', 'why': p.get('emptyWhy') or ''})
    return picked


def _promo_hit(title):
    scan = load_promo_scan() or {}
    k = _pkey(title)
    for r in (scan.get('cands') or []):
        rk = _pkey(r.get('title') or '')
        if not rk:
            continue
        if rk == k or (len(k) >= 6 and k in rk) or (len(rk) >= 6 and rk in k):
            return r
    return None


def _promo_text(title):
    """Pull the original article body of a running PROMO campaign (verbatim source)."""
    best = _promo_hit(title)
    if not best:
        return ''
    ix = os.path.join(best['path'], 'index.html')
    if not os.path.isfile(ix):
        return ''
    try:
        s = io.open(ix, encoding='utf-8', errors='ignore').read()
    except Exception:
        return ''
    s = re.sub(r'<script[\s\S]*?</script>', ' ', s, flags=re.I)
    s = re.sub(r'<style[\s\S]*?</style>', ' ', s, flags=re.I)
    s = re.sub(r'<br\s*/?>', '\n', s, flags=re.I)
    s = re.sub(r'</(p|div|li|h\d|tr)>', '\n', s, flags=re.I)
    s = re.sub(r'<[^>]+>', ' ', s)
    s = htmlmod.unescape(s)
    out = []
    skip = _pkey(title)
    for ln in s.split('\n'):
        ln = re.sub(u'[ \t\\u3000]+', ' ', ln).strip()
        if len(ln) < 4:
            continue
        if u'\u539f\u6587\u94fe\u63a5' in ln:
            continue
        if skip and len(ln) <= len(title) + 2 and _pkey(ln) == skip:
            continue
        out.append(ln)
    return '\n'.join(out)


# ---------------- VIDEO topics: Xiaohongshu competitor table ----------------
VID_TITLE = u'\u6807\u9898'
VID_LIKE = u'\u70b9\u8d5e\u6570'
VID_COL = u'\u6536\u85cf\u6570'
VID_CMT = u'\u8bc4\u8bba\u6570'
VID_AUTH = u'\u535a\u4e3b\u540d\u79f0'
# 2026-12-14：这里原来写的是「博主昵称」，而飞书《小红书视频笔记采集》表里那一列叫
# 「博主名称」——差一个字，r.get() 恒为 None，于是视频选题每张卡片的作者位都是「—」。
# 顺手留几个别名兜底，以后表头再改名字也不会整列变空。
VID_AUTH_ALT = (u'\u535a\u4e3b\u6635\u79f0', u'\u4f5c\u8005', u'\u6635\u79f0')
VID_URL = u'\u7b14\u8bb0\u94fe\u63a5'
NOTE_TS = re.compile(r'/(?:explore|discovery/item)/([0-9a-f]{24})')


def _vid_auth(r):
    """作者名：优先「博主名称」，再退别名；飞书空值会来 'None' 字符串，一并挡掉。"""
    for k in (VID_AUTH,) + VID_AUTH_ALT:
        v = (r.get(k) or '').strip()
        if v and v not in ('None', 'none', 'nan'):
            return v
    return ''


def note_ts(url):
    m = NOTE_TS.search(url or '')
    if not m:
        return 0
    try:
        return int(m.group(1)[:8], 16)
    except Exception:
        return 0


def _vid_reason(x, v):
    l, c, cm = x['l'], x['col'], x['c']
    rt = round(float(c) / max(l, 1), 1)
    if cm >= 100 or (l >= 500 and cm >= 50):
        tpl = v.get('reasonComment')
    elif rt >= 1.5 and c >= 100:
        tpl = v.get('reasonSave')
    elif l >= 1000:
        tpl = v.get('reasonHot')
    else:
        tpl = v.get('reasonNormal')
    txt = _fmt(tpl or '', l=l, col=c, c=cm, b=x['b'] or '-', rt=rt)
    low = (x['t'] or '').lower()
    for a in (v.get('angles') or []):
        if any(str(k).lower() in low for k in (a.get('kw') or [])):
            tip = a.get('tip') or ''
            if tip:
                txt += tip
            break
    return txt


def build_video():
    """Video notes that first appeared TODAY in the collection table,
    ranked by likes+saves. Falls back to the last few days when today is empty."""
    v = CFG.get('video') or {}
    days = int(v.get('days') or 7)
    topn = int(v.get('topN') or 8)
    tmpdir = tempfile.gettempdir()
    rows = []
    for off in (0, 2000):
        out = os.path.join(tmpdir, 'nmc_video_%d.ndjson' % off)
        rows.extend(run_lark(off, out, v.get('baseToken'), v.get('tableId')))

    today = datetime.date.today().isoformat()
    seen = load_seen('video')
    boot = not seen
    for r in rows:
        k = row_key(r)
        if not k or k in seen:
            continue
        # on the very first run we seed with the publish date so the table does
        # not look like "everything arrived today" forever.
        seen[k] = (str(r.get(u'\u53d1\u5e03\u65f6\u95f4') or '')[:10] or 'seed') if boot else today
    save_seen(seen, 'video')

    uniq, keys = [], set()
    for r in rows:
        k = row_key(r)
        if not k or k in keys:
            continue
        title = (r.get(VID_TITLE) or '').strip()
        if not title:
            body_txt = re.sub(r'\s+', ' ', str(r.get(u'\u6b63\u6587\u5185\u5bb9') or '')).strip()
            title = body_txt[:24]
        if not title:
            continue
        keys.add(k)
        l, col, c = to_int(r.get(VID_LIKE)), to_int(r.get(VID_COL)), to_int(r.get(VID_CMT))
        uniq.append({
            'k': k,
            't': title, 'url': clean_url(r.get(VID_URL)),
            'b': _vid_auth(r),
            'l': l, 'col': col, 'c': c, 'eng': l + col,
            'd': str(r.get(u'\u53d1\u5e03\u65f6\u95f4') or '')[:10],
            'cover': clean_cover(r.get(u'\u89c6\u9891\u94fe\u63a5/\u9996\u56fe\u94fe\u63a5')),
            'new': seen.get(k) == today,
        })
    today_d = datetime.date.today()
    lo = (today_d - datetime.timedelta(days=days)).isoformat()
    total_all = len(uniq)
    today_new = len([x for x in uniq if x['new']])
    uniq = [x for x in uniq if (x.get('d') or '')[:10] >= lo]   # 只留窗口内发布的

    fresh_days = int(v.get('freshDays') or 7)      # 发布多少天内算「新鲜」
    back_days = int(v.get('addedDays') or 3)       # 今日无新增时向前回溯几天入库

    def _age(x):
        try:
            parts = [int(z) for z in (x.get('d') or '')[:10].split('-')]
            return max(0, (today_d - datetime.date(*parts)).days)
        except Exception:
            return 999

    for x in uniq:
        x['age'] = _age(x)
        x['fresh'] = x['age'] <= fresh_days

    # 主榜 = 今天才入库的那一批；今天没有就退到近 back_days 天入库的。
    # 不拿「近 N 天全表按累计赞藏」当主榜——那排出来的是早就爆过的历史稿。
    def added_on(n):
        day = (today_d - datetime.timedelta(days=n)).isoformat()
        return [x for x in uniq if seen.get(x['k']) == day]

    base, label = [], ''
    for n in range(0, back_days + 1):
        got = added_on(n)
        if got:
            base = got
            label = (u'\u4eca\u5929\u65b0\u5165\u5e93' if n == 0
                     else u'\u8fd1 %d \u5929\u65b0\u5165\u5e93' % (n + 1))
            break
    if not base:
        # 表里没有新东西进来，就给「近 N 天新发布」的，并如实说明今日无新采集
        base = [x for x in uniq if x['fresh']]
        label = u'\u8fd1 %d \u5929\u65b0\u53d1\u5e03\uff08\u4eca\u65e5\u65e0\u65b0\u91c7\u96c6\uff09' % fresh_days

    # 新鲜的先排、老的沉底；同段内按赞+藏
    base.sort(key=lambda x: (0 if x['fresh'] else 1, -x['eng']))
    pool = base[:max(topn, 200)]
    label = label + u' \u00b7 \u5171 %d \u6761' % len(base)
    top = pool[:max(topn, 200)]
    for x in top:
        x['r'] = _vid_reason(x, v)
    return {'updatedAt': now_str(), 'video': {
        'total': total_all, 'inWindow': len(uniq), 'todayNew': today_new,
        'label': label, 'days': days, 'freshDays': fresh_days, 'shown': len(top),
        'pool': len(pool), 'items': top}}


# ---------------- PROMO: reprint the archived campaign verbatim ----------------
PROMO_IMG_ROOT = os.path.join(BASE, 'out', 'promo')


class _HtmlBlocks(HTMLParser):
    """Walk an archived article and keep text blocks plus images in document order."""

    BLOCK = ('p', 'div', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'tr', 'br')

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.blocks = []
        self.buf = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.skip += 1
            return
        if tag == 'img':
            self.flush()
            src = dict(attrs).get('src') or ''
            if src:
                self.blocks.append(('img', src))
            return
        if tag == 'br':
            self.buf.append('\n')

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.skip = max(0, self.skip - 1)
            return
        if tag in self.BLOCK:
            self.flush()

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)

    def flush(self):
        t = re.sub(u'[ \\t\u3000]+', u' ', ''.join(self.buf)).strip()
        self.buf = []
        if t:
            self.blocks.append(('p', t))


def _promo_blocks(path):
    ix = os.path.join(path, 'index.html')
    if not os.path.isfile(ix):
        return []
    try:
        s = io.open(ix, encoding='utf-8', errors='ignore').read()
    except Exception:
        return []
    h = _HtmlBlocks()
    try:
        h.feed(s)
        h.close()
    except Exception:
        pass
    h.flush()
    return h.blocks


def _promo_prepare(title):
    pr = _promo_hit(title)
    if not pr:
        return None
    path = pr['path']
    cid = hashlib.md5(path.encode('utf-8')).hexdigest()[:12]
    blocks = _promo_blocks(path)
    if not blocks:
        return None
    out_dir = os.path.join(PROMO_IMG_ROOT, cid)
    src_dir = os.path.join(path, 'images')
    amap = {}
    for kind, v in blocks:
        if kind != 'img':
            continue
        if v.startswith('http') or v.startswith('data:'):
            amap[v] = v
            continue
        fn = os.path.basename(v.split('?')[0])
        for sp in (os.path.join(src_dir, fn), os.path.join(path, v.lstrip('./'))):
            if os.path.isfile(sp):
                try:
                    if not os.path.isdir(out_dir):
                        os.makedirs(out_dir)
                    shutil.copy2(sp, os.path.join(out_dir, fn))
                    amap[v] = '/out/promo/%s/%s' % (cid, fn)
                except Exception:
                    pass
                break
    nt = _norm_block(title)
    nt_loose = _norm_block(re.sub(u'[（(][^）)]*[）)]', u'', title or ''))
    skip_date = re.compile(u'^\\s*2\\d{3}\\s*\u5e74')
    # archived pages repeat the headline 2-3 times at the top: drop the first few
    clean = []
    for kind, v in blocks:
        if kind == 'p':
            v = re.sub(u'\n{2,}', u'\n', v).strip()
            rows = [ln.strip() for ln in v.split(u'\n')]
            def _is_title(ln):
                nl = _norm_block(ln)
                if nt and nl == nt:
                    return True
                if nt_loose and len(nt_loose) >= 8:
                    return _norm_block(re.sub(u'[（(][^）)]*[）)]', u'', ln)) == nt_loose
                return False
            rows = [ln for ln in rows if ln and not _is_title(ln)]
            if not rows:
                continue
            v = u'\n'.join(rows)
            if u'\u539f\u6587\u94fe\u63a5' in v:
                continue
            if skip_date.match(v) and u'\u6559\u80b2\u5b66\u82d1' in v:
                continue
        clean.append((kind, v))
    return {'cid': cid, 'blocks': clean, 'amap': amap, 'hit': pr}


def render_promo_html(title, blocks, amap, pal, meta, lede):
    main = pal.get('main') or '#2563EB'
    P = ('font-size:15px;color:#626262;text-align:justify;line-height:1.75;'
         'letter-spacing:1px;margin:0 0 13px;padding:0;')
    out = []
    out.append('<section style="max-width:680px;margin:0 auto;padding:24px 16px;'
               "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;"
               'font-size:15px;line-height:1.75;color:#626262;">')
    # 原文直出同样不带标题/署名，复制即纯正文
    if lede:
        out.append('<section style="background-color:%s;border-left:3px solid %s;'
                   'border-radius:0 6px 6px 0;padding:14px 16px;margin:0 0 26px;">'
                   % (pal.get('ledeBg') or '#EAF3FF', main))
        out.append('<p style="margin:0;padding:0;font-size:14px;line-height:1.75;'
                   'letter-spacing:1px;color:#4a5563;">%s</p></section>' % esc_html(lede))
    for kind, v in blocks:
        if kind == 'img':
            url = amap.get(v)
            if not url:
                continue
            out.append('<p style="margin:16px 0;padding:0;text-align:center;">'
                       '<img src="%s" style="max-width:100%%;height:auto;display:block;'
                       'margin:0 auto;border-radius:6px;"></p>' % esc_html(url))
        else:
            out.append('<p style="%s">%s</p>' % (P, esc_html(v).replace('\n', '<br>')))
    out.append('</section>')
    return ''.join(out)


def build_promo_article(title, acct, col):
    """PROMO column: show the archived campaign exactly as published (no LLM, no rewrite)."""
    c = CFG.get('create') or {}
    prep = _promo_prepare(title)
    if not prep:
        raise RuntimeError('PROMO source not found in the local wcplusPro export')
    pals = c.get('palettes') or {}
    pal_id = (c.get('paletteByCol') or {}).get('PROMO') or c.get('defaultPalette') or '01'
    pal = pals.get(pal_id) or {'name': '', 'main': '#2563EB', 'ledeBg': '#EAF3FF'}
    meta = ' | '.join([x for x in [acct, col, time.strftime('%Y-%m-%d')] if x])
    html = render_promo_html(title, prep['blocks'], prep['amap'], pal, meta,
                             c.get('promoExpressLede') or '')
    lines = [title]
    for kind, v in prep['blocks']:
        if kind == 'p':
            lines.append(v)
    text = '\n'.join(lines)
    full = ('<!DOCTYPE html><html><head><meta charset="utf-8"><title>%s</title></head>'
            '<body>%s</body></html>' % (esc_html(title), html))
    return {'title': title, 'html': html, 'full': full, 'text': text,
            'acct': acct, 'col': col, 'palette': pal_id,
            'paletteName': pal.get('name', ''), 'ts': time.strftime('%Y-%m-%d %H:%M'),
            'verbatim': True,
            'imgs': len([1 for k, _ in prep['blocks'] if k == 'img']),
            'blocks': len(prep['blocks'])}


def parse_json_loose(txt):
    t = (txt or '').strip()
    if t.startswith('```'):
        t = t.split('\n', 1)[1] if '\n' in t else t
        if t.endswith('```'):
            t = t[:-3]
        t = t.strip()
    i, j = t.find('{'), t.rfind('}')
    if i >= 0 and j > i:
        t = t[i:j + 1]
    return json.loads(t)


SEARCH_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
             '(KHTML, like Gecko) Chrome/131.0 Safari/537.36')
DATE_RE = re.compile(r'20\d{2}\s*[-/\u5e74]\s*\d{1,2}\s*[-/\u6708]\s*\d{1,2}')


def _search_links(q, limit=14):
    """Bing SERP -> [(url, title)]. `site:` in the query is what keeps results on official hosts."""
    url = ('https://www.bing.com/search?q=' + urllib.parse.quote(q)
           + '&setlang=zh-CN&count=30')
    req = urllib.request.Request(url, headers={'User-Agent': SEARCH_UA,
                                               'Accept-Language': 'zh-CN,zh;q=0.9'})
    h = urllib.request.urlopen(req, timeout=20).read().decode('utf-8', 'ignore')
    out = []
    for m in re.finditer(r'<h2><a[^>]+href="(https?://[^"]+)"[^>]*>(.*?)</a>', h):
        u = htmlmod.unescape(m.group(1))
        t = htmlmod.unescape(re.sub(r'<[^>]+>', '', m.group(2))).strip()
        if u.startswith('http') and t:
            out.append((u, t))
        if len(out) >= limit:
            break
    return out


def _fetch_page(url):
    """Return (title, text) for a real page; github goes through fetch_github."""
    if 'github.com' in url:
        try:
            txt = fetch_url_text(url)
        except Exception:
            txt = ''
        slug = url.rstrip('/').split('github.com/')[-1]
        return (slug, txt)
    req = urllib.request.Request(url, headers={'User-Agent': SEARCH_UA,
                                               'Accept-Language': 'zh-CN,zh;q=0.9'})
    raw = urllib.request.urlopen(req, timeout=25).read()
    try:
        page = raw.decode('utf-8')
    except Exception:
        page = raw.decode('gbk', 'replace')
    m = re.search(r'(?is)<title[^>]*>(.*?)</title>', page)
    title = htmlmod.unescape(re.sub(r'\s+', ' ', m.group(1))).strip() if m else ''
    body = re.sub(r'(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>', ' ', page)
    body = re.sub(r'(?s)<[^>]+>', ' ', body)
    body = htmlmod.unescape(body)
    body = re.sub(r'[ \t\r\f\v]+', ' ', body)
    body = re.sub(r'\n\s*\n+', '\n', body).strip()
    return title, body


def _find_date(text):
    m = DATE_RE.search(text or '')
    return re.sub(r'\s+', '', m.group(0)) if m else ''


def _verified_pool(col):
    """Search the real web and return only pages we actually fetched."""
    g = CFG.get('gzh') or {}
    rules = (g.get('verifyRules') or {}).get(col) or {}
    hosts = rules.get('hosts') or []
    must = rules.get('must') or []
    topic = rules.get('topic') or []
    max_days = int(rules.get('maxDays') or 0)
    queries = rules.get('queries') or []
    have = set()
    for c in ((g.get('manual') or {}).get('cols') or []):
        for k in (c.get('cands') or []):
            u = (k.get('srcUrl') or '').strip()
            if u:
                have.add(u)
    pool, seen = [], set()
    for q in queries:
        try:
            links = _search_links(q)
        except Exception as e:
            log('[WARN] search fail: %s %s' % (q[:24], str(e)[:70]))
            continue
        for u, t in links:
            if u in seen or u in have:
                continue
            if hosts and not any(h in u for h in hosts):
                continue
            path = urllib.parse.urlparse(u).path.lower()
            if path in ('', '/') or path.endswith(('index.htm', 'index.html', 'index.shtml',
                                                   'main.htm', 'default.htm', 'index.jsp')):
                continue                   # 列表/首页不是一条具体通知，正文会是整页目录
            key = u.split('#')[0].rstrip('/')
            if key in seen:
                continue
            seen.add(key)
            try:
                title, body = _fetch_page(u)
            except Exception:
                continue
            if len(body) < (400 if 'github.com' in u else 800):
                continue
            if must and not any(k in body for k in must):
                continue
            if topic and not any(k in body for k in topic):
                continue
            dt = _find_date(body)
            if max_days and dt:
                try:
                    y, m, d = [int(x) for x in re.findall(r'\d+', dt)[:3]]
                    if (datetime.date.today() - datetime.date(y, m, d)).days > max_days:
                        continue
                except Exception:
                    pass
            pool.append({'url': u, 'title': title or t,
                         'text': re.sub(r'\s+', ' ', body)[:6000],
                         'date': dt, 'sortkey': ''.join(re.findall(r'\d+', dt)) or '0'})
            if len(pool) >= 10:
                break
        if len(pool) >= 10:
            break
    pool.sort(key=lambda x: -len(x['sortkey']))
    return pool


def _pick_verified(col, pool, n=3):
    """Let the model choose + rewrite titles, but only from pages we already fetched."""
    g = CFG.get('gzh') or {}
    man = g.get('manual') or {}
    target = None
    for c in (man.get('cols') or []):
        if c.get('col') == col:
            target = c
            break
    head = g.get('verifyPickHead') or ''
    brief = []
    for i, p in enumerate(pool):
        brief.append('[%d] %s | %s\n%s' % (i, p['title'][:80], p['date'], p['text'][:600]))
    prompt = (head.replace('{col}', col)
                  .replace('{name}', (target or {}).get('name') or '')
                  .replace('{how}', (target or {}).get('how') or '')
                  .replace('{rule}', (target or {}).get('rule') or '')
                  .replace('{n}', str(n))
                  .replace('{items}', '\n\n'.join(brief)))
    txt = call_llm(prompt, 1200, temperature=0.5)
    try:
        data = parse_json_loose(txt) or {}
    except Exception:
        data = {}
    out = []
    if not (data.get('picks') or []):
        # 模型输出坏了也不能白跑：直接拿抓到的页标题当选题，正文原样带上
        for src in pool[:n]:
            raw = (src['title'] or '').strip()
            t = re.split(r'\s*[-_|\u2014]\s*', raw)[0].strip()[:30] or src['url'][-24:]
            out.append({'t': t, 'why': (src['text'][:90] + '\u2026'), 'src': src})
        return out
    for it in (data.get('picks') or []):
        try:
            idx = int(it.get('i'))
        except Exception:
            continue
        if idx < 0 or idx >= len(pool):
            continue
        src = pool[idx]
        t = (it.get('t') or '').strip()
        if not t:
            continue
        # guard: a number in the title that is not in the source text means the model made it up
        bad = [d for d in re.findall(r'\d+', t) if d not in src['text'] and len(d) > 1]
        if bad:
            t = src['title'][:30]
        out.append({'t': t, 'why': (it.get('why') or '').strip(), 'src': src})
        if len(out) >= n:
            break
    return out


HIST_KEY = {'OFFICIAL': 'official', 'SUBMIT': 'submit', 'HIRE': 'hire',
            'PROMO': 'promo', 'TOOL': 'ahp', 'SKILL': 'ahp'}


def _body_cache_path(url):
    d = os.path.join(CACHE_DIR, 'body')
    try:
        if not os.path.isdir(d):
            os.makedirs(d)
    except Exception:
        return None
    import hashlib
    return os.path.join(d, hashlib.md5((url or '').encode('utf-8')).hexdigest() + '.txt')


def _body_get(url, max_age=3 * 24 * 3600, maxtok=6000):
    fp = _body_cache_path(url)
    if not fp or not os.path.isfile(fp):
        return ''
    try:
        if time.time() - os.path.getmtime(fp) > max_age:
            return ''
        with io.open(fp, encoding='utf-8') as f:
            return f.read()[:maxtok]
    except Exception:
        return ''


def _body_put(url, txt):
    fp = _body_cache_path(url)
    if not fp or not txt:
        return
    try:
        with io.open(fp, 'w', encoding='utf-8') as f:
            f.write(txt)
    except Exception:
        pass


def _fill_bodies(items):
    """Fetch page bodies for several urls in parallel (cache first)."""
    from concurrent.futures import ThreadPoolExecutor
    todo = [it for it in items if not it.get('material')]

    def one(it):
        u = it.get('srcUrl') or ''
        if not u:
            return
        cached = _body_get(u)
        if cached:
            it['material'] = cached
            return
        try:
            body = fetch_url_text(u)
            if body and len(body) > 400:
                body = re.sub(r'\s+', ' ', body)[:6000]
                it['material'] = body
                _body_put(u, body)
        except Exception as e:
            log('[WARN] body fetch fail %s: %s' % (u[:40], str(e)[:60]))

    if todo:
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(one, todo))
    return items


def _cands_from_history(col, limit=3, days=21, ignore_seen=False):
    """Pull already-verified picks out of the daily automation output.

    These files are written only after the automation re-checked the source page
    (real url + doc number + facts), so nothing here is model invention.
    """
    g = CFG.get('gzh') or {}
    key = HIST_KEY.get(col)
    if not key:
        return []
    root = os.path.join(os.path.dirname(BASE), '_daily')
    have = set()
    for c in ((g.get('manual') or {}).get('cols') or []):
        for k in (c.get('cands') or []):
            u = (k.get('srcUrl') or '').strip().rstrip('/')
            if u:
                have.add(u)
    out = []
    today = datetime.date.today()
    for i in range(days):
        d = (today - datetime.timedelta(days=i)).isoformat()
        fp = os.path.join(root, 'candidates_%s.json' % d)
        if not os.path.isfile(fp):
            continue
        try:
            js = json.load(io.open(fp, encoding='utf-8'))
        except Exception:
            continue
        if not isinstance(js, dict):
            continue
        arr = js.get(key) or []
        if not isinstance(arr, list):
            continue
        for it in arr:
            if not isinstance(it, dict):
                continue
            if col in ('TOOL', 'SKILL') and (it.get('role') or '') != col:
                continue
            url = (it.get('url') or it.get('repo_url') or '').strip()
            if col in ('TOOL', 'SKILL') and not url:
                repo = (it.get('repo') or '').strip()
                url = ('https://github.com/' + repo) if repo else ''
            if not url:
                continue
            if (not ignore_seen) and url.rstrip('/') in have:
                continue
            have.add(url.rstrip('/'))
            name = (it.get('name') or it.get('repo') or '').strip()
            if not name:
                continue
            src = (it.get('src') or '').strip()
            pub = (it.get('pub') or '').strip()
            label = (src + ((' ' + pub) if pub else '')) if src else (it.get('repo') or '')
            if col in ('TOOL', 'SKILL') and it.get('stars'):
                label = '%s · %s stars' % (it.get('repo') or '', it.get('stars'))
            why = (it.get('facts') or it.get('why') or '').strip()
            out.append({'t': name, 'src': label[:60], 'srcUrl': url,
                        'st': g.get('verifiedTag') or 'verified', 'stType': 'ok',
                        'why': why[:300], 'material': ''})
            if len(out) >= limit:
                return out
    return out


def _github_search(q, min_stars=0, limit=8):
    """Real, live GitHub repos -- no model invention."""
    url = ('https://api.github.com/search/repositories?q=' + urllib.parse.quote(q)
           + '&sort=stars&order=desc&per_page=' + str(limit))
    req = urllib.request.Request(url, headers={'User-Agent': SEARCH_UA,
                                               'Accept': 'application/vnd.github+json'})
    d = json.loads(urllib.request.urlopen(req, timeout=20).read().decode('utf-8'))
    out = []
    for it in (d.get('items') or []):
        stars = int(it.get('stargazers_count') or 0)
        if stars < min_stars:
            continue
        out.append({'url': it.get('html_url') or '',
                    'title': it.get('full_name') or '',
                    'text': (it.get('description') or '') + ' | stars ' + str(stars)
                            + ' | pushed ' + str(it.get('pushed_at') or '')[:10],
                    'date': str(it.get('pushed_at') or '')[:10],
                    'stars': stars, 'repo': it.get('full_name') or ''})
    return out


def _list_crawl(rules, limit=8):
    """Crawl a column's seed list pages and return real detail pages."""
    href_re = re.compile(rules.get('hrefRe') or r'.')
    kw = rules.get('kw') or []
    out, seen = [], set()
    for seed in (rules.get('seeds') or []):
        try:
            req = urllib.request.Request(seed, headers={'User-Agent': SEARCH_UA})
            raw = urllib.request.urlopen(req, timeout=20).read()
            try:
                h = raw.decode('utf-8')
            except Exception:
                h = raw.decode('gbk', 'replace')
        except Exception as e:
            log('[WARN] seed fail %s: %s' % (seed[:40], str(e)[:60]))
            continue
        for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>\s*([^<]{6,80})\s*</a>', h):
            href, title = m.group(1), htmlmod.unescape(m.group(2)).strip()
            if not href_re.search(href):
                continue
            u = urllib.parse.urljoin(seed, href)
            if u in seen:
                continue
            if kw and not any(k in title for k in kw):
                continue
            seen.add(u)
            try:
                _, body = _fetch_page(u)
            except Exception:
                continue
            body = re.sub(r'\s+', ' ', body)
            if len(body) < 600:
                continue
            topic = rules.get('topic') or []
            if topic and not any(k in (title + body[:2000]) for k in topic):
                continue
            md = int(rules.get('maxDays') or 0)
            if md:
                pd = _find_date(body)
                if pd:
                    try:
                        y, m0, d0 = [int(x) for x in re.findall(r'\d+', pd)[:3]]
                        if (datetime.date.today() - datetime.date(y, m0, d0)).days > md:
                            continue
                    except Exception:
                        pass
            idx = body.find(title)
            tail = body[idx + len(title):] if idx >= 0 else body
            tail = re.sub(r'(\u767b\u5f55|Languages|English|\u4fc4\u8bed|\u65e5\u672c\u8bed|'
                          r'Deutsch|Fran|\u65e0\u969c\u788d|\u957f\u8005\u7248|\u5fae\u4fe1\u626b\u4e00\u626b)',
                          ' ', tail)
            out.append({'url': u, 'title': title, 'text': body[:6000],
                        'why': re.sub(r'\s+', ' ', tail).strip()[:110],
                        'date': _find_date(body), 'stars': 0})
            if len(out) >= limit:
                return out
    return out


def _live_col_task(col):
    """Run ONE column's own source task (no scheduled job involved)."""
    g = CFG.get('gzh') or {}
    rules = (g.get('liveRules') or {}).get(col) or {}
    mode = rules.get('mode') or ''
    items = []
    if mode == 'github':
        for q in (rules.get('queries') or []):
            try:
                items += _github_search(q, int(rules.get('minStars') or 0))
            except Exception as e:
                log('[WARN] gh search %s: %s' % (q[:20], str(e)[:60]))
    elif mode == 'list':
        items = _list_crawl(rules)
    if not items:
        return []

    have = set()
    for c in ((g.get('manual') or {}).get('cols') or []):
        for k in (c.get('cands') or []):
            u = (k.get('srcUrl') or '').strip().rstrip('/')
            if u:
                have.add(u)
    items = [x for x in items if x['url'].rstrip('/') not in have]
    if not items:
        return []

    head = g.get('livePickHead') or ''
    brief = []
    for i, it in enumerate(items[:10]):
        brief.append('[%d] %s | %s\n%s' % (i, it['title'][:80], it['date'], it['text'][:420]))
    prompt = (head.replace('{col}', col)
                  .replace('{how}', rules.get('how') or '')
                  .replace('{rule}', rules.get('rule') or '')
                  .replace('{items}', '\n\n'.join(brief)))
    try:
        txt = call_llm(prompt, 900, temperature=0.4)
    except Exception as e:
        log('[WARN] live curate llm: %s' % str(e)[:80])
        txt = ''
    picks = []
    for line in (txt or '').split('\n'):
        parts = [x.strip() for x in line.replace('\uff5c', '|').split('|')]
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        idx = int(parts[0])
        if idx < 0 or idx >= len(items):
            continue
        t, why = parts[1], parts[2]
        if not t or len(t) < 6:
            continue
        bad = [d for d in re.findall(r'\d+', t) if len(d) > 1 and d not in items[idx]['text']]
        if bad:
            t = items[idx]['title'][:30]
        picks.append({'t': t, 'why': why, 'src': items[idx]})
        if len(picks) >= 3:
            break
    if not picks:
        for it in items[:3]:
            picks.append({'t': it['title'][:30],
                          'why': (it.get('why') or it['text'][:90]), 'src': it})
    return picks


def refresh_gzh_col(col):
    """Regenerate a single column's candidate list (选题方向 only, never fabricates sources)."""
    g = CFG.get('gzh') or {}
    man = g.get('manual') or {}
    col = (col or '').strip()
    target = None
    for c in (man.get('cols') or []):
        if c.get('col') == col:
            target = c
            break
    if not target:
        raise RuntimeError('unknown column: ' + col)
    have = []
    for c in (man.get('cols') or []):
        for k in (c.get('cands') or []):
            t = (k.get('t') or '').strip()
            if t:
                have.append(t)
    if col == 'PROMO':
        # PROMO is data-driven: rotate real entries from the wcplusPro scan, never let the model invent an activity
        try:
            pr = CFG.setdefault('promo', {})
            old_lim = pr.get('maxCands')
            pr['maxCands'] = 8          # 刷新时多取几条，才能在已展示之外换出新的
            try:
                allc = build_promo_cands()
            finally:
                pr['maxCands'] = old_lim
        except Exception as e:
            log('[WARN] promo refresh scan failed: %s' % str(e)[:160])
            allc = []
        if not allc:
            raise RuntimeError('promo scan returned nothing')
        cur = set(k.get('t') for k in (target.get('cands') or []))
        picked = [k for k in allc if k.get('t') not in cur][:3] or allc[:3]
        target['cands'] = (picked + (target.get('cands') or []))[:6]
        man['date'] = datetime.date.today().isoformat()
        g['manual'] = man
        CFG['gzh'] = g
        with io.open(CFG_PATH, 'w', encoding='utf-8') as fh:
            json.dump(CFG, fh, ensure_ascii=False, indent=2)
        try:
            cf = _cache_path('gzh-%s.json' % datetime.date.today().isoformat())
            if os.path.isfile(cf):
                os.remove(cf)
        except Exception:
            pass
        log('gzh refresh PROMO -> %d from scan' % len(picked))
        return {'col': col, 'note': man.get('note') or '',
            'cols': _topic_filter_cols(_drop_stale_cands(man.get('cols') or []))}

    if (g.get('verifyRules') or {}).get(col):
        # 1) 先跑这一类自己的取数任务（实时）
        fresh = []
        try:
            picks = _live_col_task(col)
        except Exception as e:
            log('[WARN] live task %s: %s' % (col, str(e)[:100]))
            picks = []
        for it in picks:
            src = it['src']
            host = urllib.parse.urlparse(src['url']).netloc or src.get('repo') or ''
            label = host + ((' ' + src['date']) if src.get('date') else '')
            if src.get('stars'):
                label = '%s · %s stars' % (src.get('repo') or host, src['stars'])
            fresh.append({'t': it['t'], 'src': label[:60], 'srcUrl': src['url'],
                          'st': g.get('verifiedTag') or 'verified', 'stType': 'ok',
                          'why': it['why'], 'material': src['text'][:6000]})
            if src.get('stars') and not src['url'].startswith('https://github.com/'):
                fresh[-1]['srcUrl'] = 'https://github.com/' + src['url']
        # 2) 实时没取到新的，退回已核实的存量
        if not fresh:
            fresh = _cands_from_history(col, 3)
        if not fresh:
            # 全都展示过：放宽"已看过"限制，重给一批已核实的
            fresh = _cands_from_history(col, 3, ignore_seen=True)
        if not fresh:
            # 仍然没有：不清空、不报错，保留现有候选并提示
            if target.get('cands'):
                log('gzh refresh %s -> reuse current cands (all recent ones shown)' % col)
                return {'col': col,
                        'note': g.get('verifyReuse')
                                or '最近三周的已核实选题已全部展示过，下面是当前这批；等下一次定时生成会有新的。',
                        'reused': True,
                        'cols': _topic_filter_cols(_drop_stale_cands(man.get('cols') or []))}
            raise RuntimeError(g.get('verifyEmpty') or 'nothing verified yet')
        for it in fresh:
            if len(it.get('material') or '') < 600 and 'github.com' in (it.get('srcUrl') or ''):
                it['material'] = ''
        _fill_bodies(fresh)
        # 正文抓不到的不要：没有原文就没法核实，也没法创作
        fresh = [it for it in fresh if it.get('material')]
        if not fresh:
            # 正文抓不到（学校官网证书/403 等）：保留现有候选，不把栏目清空
            if target.get('cands'):
                log('gzh refresh %s -> keep cands (body fetch failed)' % col)
                return {'col': col,
                        'note': g.get('bodyFail')
                                or '官网正文这次没抓到（证书或限流），先保留当前这批；稍后再点刷新即可。',
                        'reused': True,
                        'cols': _topic_filter_cols(_drop_stale_cands(man.get('cols') or []))}
            raise RuntimeError(g.get('bodyFail') or g.get('verifyEmpty') or 'nothing verified yet')
        # 追加模式：新抓到的排在前面，旧的不丢；按标题/链接去重，上限 8 条
        merged, seen_t, seen_u = [], set(), set()
        for k in (fresh + (target.get('cands') or [])):
            tt = (k.get('t') or '').strip()
            uu = (k.get('srcUrl') or '').strip().rstrip('/')
            if (tt and tt in seen_t) or (uu and uu in seen_u):
                continue
            if tt:
                seen_t.add(tt)
            if uu:
                seen_u.add(uu)
            merged.append(k)
        if len(merged) < 3:
            for k in (target.get('cands') or []):
                if k not in merged:
                    merged.append(k)
        target['cands'] = merged[:8]
        man['date'] = datetime.date.today().isoformat()
        g['manual'] = man
        CFG['gzh'] = g
        with io.open(CFG_PATH, 'w', encoding='utf-8') as fh:
            json.dump(CFG, fh, ensure_ascii=False, indent=2)
        try:
            cf = _cache_path('gzh-%s.json' % datetime.date.today().isoformat())
            if os.path.isfile(cf):
                os.remove(cf)
        except Exception:
            pass
        log('gzh refresh %s -> %d verified from history' % (col, len(fresh)))
        return {'col': col, 'note': man.get('note') or '',
            'cols': _topic_filter_cols(_drop_stale_cands(man.get('cols') or []))}

    n = 3
    head = g.get('refreshHead') or ''
    prompt = (head.replace('{acct}', target.get('acct') or '')
                  .replace('{col}', col)
                  .replace('{name}', target.get('name') or '')
                  .replace('{how}', target.get('how') or '')
                  .replace('{rule}', target.get('rule') or '')
                  .replace('{have}', '\n'.join('- ' + x for x in have[:24]) or 'none')
                  .replace('{n}', str(n)))
    txt = call_llm(prompt, 1200, temperature=0.9)
    data = parse_json_loose(txt) or {}
    new = []
    for it in (data.get('cands') or []):
        if not isinstance(it, dict):
            continue
        t = (it.get('t') or '').strip()
        if not t or t in have:
            continue
        q = (it.get('query') or '').strip()
        new.append({
            't': t,
            'src': (g.get('refreshSrcPrefix') or 'to verify: ') + q if q else (g.get('refreshNote') or ''),
            'srcUrl': '',
            'st': g.get('refreshTag') or 'needs source check',
            'stType': 'warn',
            'why': (it.get('why') or '').strip(),
            'material': '',
        })
        if len(new) >= n:
            break
    if not new:
        raise RuntimeError('no new candidates')
    target['cands'] = (new + (target.get('cands') or []))[:6]
    man['date'] = datetime.date.today().isoformat()
    g['manual'] = man
    CFG['gzh'] = g
    with io.open(CFG_PATH, 'w', encoding='utf-8') as fh:
        json.dump(CFG, fh, ensure_ascii=False, indent=2)
    try:
        cf = _cache_path('gzh-%s.json' % datetime.date.today().isoformat())
        if os.path.isfile(cf):
            os.remove(cf)
    except Exception:
        pass
    log('gzh refresh %s -> %d new' % (col, len(new)))
    return {'col': col, 'note': man.get('note') or '',
            'cols': _topic_filter_cols(_drop_stale_cands(man.get('cols') or []))}


V2_TITLE = u'\u89c6\u9891\u6807\u9898'
V2_AUTH = u'\u4f5c\u8005\u6635\u79f0'
V2_LIKE = u'\u70b9\u8d5e\u6570'
V2_COL = u'\u6536\u85cf\u6570'
V2_CMT = u'\u8bc4\u8bba\u6570'
V2_PUB = u'\u53d1\u5e03\u65f6\u95f4'
V2_GOT = u'\u91c7\u96c6\u65e5\u671f'
V2_URL = u'\u6296\u97f3\u4f5c\u54c1\u94fe\u63a5'
V2_KW = u'\u5173\u952e\u8bcd'
V2_SEC = u'\u89c6\u9891\u65f6\u957f/\u79d2'
V2_COVER = u'\u5c01\u9762\u56fe'


def _md_url(v):
    """Douyin link field comes as [url](url) markdown -- take the first http url."""
    m = re.search(r'https?://[^\s\)\]]+', str(v or ''))
    return m.group(0) if m else ''


def build_video2():
    """Douyin clips that entered the table TODAY, ranked by likes+saves."""
    v = CFG.get('video2') or {}
    topn = int(v.get('topN') or 8)
    days = int(v.get('days') or 7)
    tmpdir = tempfile.gettempdir()
    rows = []
    for off in (0, 2000):
        out = os.path.join(tmpdir, 'nmc_v2_%d.ndjson' % off)
        rows.extend(run_lark(off, out, v.get('baseToken'), v.get('tableId')))

    today = datetime.date.today().isoformat()
    lo = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()

    uniq, keys = [], set()
    for r in rows:
        title = (r.get(V2_TITLE) or '').strip()
        url = _md_url(r.get(V2_URL))
        k = url or title
        if not k or k in keys:
            continue
        keys.add(k)
        l, col, cmt = to_int(r.get(V2_LIKE)), to_int(r.get(V2_COL)), to_int(r.get(V2_CMT))
        uniq.append({
            'k': k,
            't': (re.split(r'\s*#', title)[0].strip() or title)[:60] or k[-24:],
            'url': url,
            'b': (r.get(V2_AUTH) or '').strip(),
            'l': l, 'col': col, 'c': cmt, 'eng': l + col,
            'd': str(r.get(V2_GOT) or '')[:10],
            'p': str(r.get(V2_PUB) or '')[:16],
            'img': clean_cover(r.get(u'\u5c01\u9762\u56fe') or r.get(u'\u5c01\u9762')),
            'cover': clean_cover(r.get(u'\u5c01\u9762\u56fe') or r.get(u'\u5c01\u9762')),
            'kw': (r.get(V2_KW) or '').strip(),
            'sec': to_int(r.get(V2_SEC)),
            'img': str(r.get(V2_COVER) or '')[:2000],
        })

    # 只保留「近 days 天内发布」的内容；采集日期不算，老视频再被采到也不进来
    uniq = [x for x in uniq if (x.get('p') or '')[:10] >= lo and (x.get('p') or '').strip()]
    # 主榜只要「今天采集到的」这批；今天没有就退到近 N 天采集的。
    # 不再把全表按赞+藏拼在后面——那等于用历史累计给选题排名。
    back_days = int(v.get('addedDays') or 3)
    fresh_days = int(v.get('freshDays') or 7)
    vd = datetime.date.today()

    def _vage(x):
        try:
            parts = [int(z) for z in (x.get('p') or '')[:10].split('-')]
            return max(0, (vd - datetime.date(*parts)).days)
        except Exception:
            return 999

    for x in uniq:
        x['today'] = (x['d'] == vd.isoformat())
        x['age'] = _vage(x)
        x['fresh'] = x['age'] <= fresh_days

    base, label = [], ''
    for n in range(0, back_days + 1):
        day = (vd - datetime.timedelta(days=n)).isoformat()
        got = [x for x in uniq if x['d'] == day]
        if got:
            base = got
            if n == 0:
                label = v.get('labelToday') or u'\u4eca\u5929\u91c7\u96c6'
            else:
                label = u'\u8fd1 %d \u5929\u91c7\u96c6' % (n + 1)
            break
    if not base:
        base = [x for x in uniq if x['fresh']]
        label = u'\u8fd1 %d \u5929\u65b0\u53d1\u5e03\uff08\u4eca\u65e5\u65e0\u65b0\u91c7\u96c6\uff09' % fresh_days

    base.sort(key=lambda x: (0 if x['fresh'] else 1, -x['eng']))
    pool = base[:max(topn, 200)]
    label = label + u' \u00b7 \u5171 %d \u6761' % len(base)
    top = pool[:max(topn, 200)]
    today_new = len([x for x in uniq if x['today']])
    for n, x in enumerate(top, 1):
        tpl = v.get('reasonHigh') if x['eng'] >= 10000 else v.get('reasonMid')
        tpl = tpl or '{l}/{col}/{c}/{n}'
        x['r'] = (tpl.replace('{l}', str(x['l'])).replace('{col}', str(x['col']))
                     .replace('{c}', str(x['c'])).replace('{n}', str(n)))
        if x.get('kw'):
            x['r'] = x['r'] + ' \u00b7 ' + x['kw']
    return {'updatedAt': now_str(), 'video2': {
        'total': len(uniq), 'todayNew': today_new, 'label': label,
        'freshDays': fresh_days, 'shown': len(top), 'pool': len(pool), 'items': top}}


def build_gzh(avoid=None):
    g = CFG['gzh']
    today = datetime.date.today().isoformat()
    man = g.get('manual') or {}
    if man.get('date') == today and man.get('cols'):
        log('gzh manual candidates: %d cols for %s' % (len(man['cols']), today))
        return {'updatedAt': now_str(),
                'gzh': {'note': man.get('note') or '', 'cols': man['cols'], 'manual': True}}
    cols_txt = []
    for c in g['columns']:
        cols_txt.append('-' + c['acct'] + ' / ' + c['col'] + ' / ' + c['name'] + '\n  HOW: ' + c['how'] + '\n  REDLINE: ' + c['rule'])
    prompt = (g['promptHead']
              .replace('{today}', today)
              .replace('{columns}', '\n'.join(cols_txt))
              .replace('{verified}', '\n'.join(g.get('verifiedLeads', [])))
              .replace('{published}', '; '.join(g.get('todayPublished', []))))
    if avoid:
        hint = g.get('avoidHint') or ''
        if hint:
            prompt = prompt + '\n\n' + hint.replace('{avoid}', ' / '.join(avoid[:24]))
    txt = call_llm(prompt)
    data = parse_json_loose(txt)
    cols = []
    for c in g['columns']:
        if c['col'] == 'PROMO':
            try:
                pc = build_promo_cands()
            except Exception as e:
                log('[WARN] promo cands failed: %s' % str(e)[:200])
                pc = []
            cols.append({'acct': c['acct'], 'col': c['col'], 'name': c['name'],
                         'how': c['how'], 'rule': c['rule'], 'cands': pc})
            continue
        cands = data.get(c['col']) or []
        norm = []
        for k in cands[:3]:
            st = k.get('st') or ''
            stt = k.get('stType') or ('ok' if st == u'\u53ef\u505a' else 'warn')
            norm.append({'t': k.get('t', ''), 'st': st, 'stType': stt,
                         'src': k.get('src', ''), 'why': k.get('why', '')})
        cols.append({'acct': c['acct'], 'col': c['col'], 'name': c['name'],
                     'how': c['how'], 'rule': c['rule'], 'cands': norm})
    note = CFG.get('gzh_note') or u'\u5df2\u6309\u516d\u680f\u89c4\u5219\u751f\u6210\uff08\u6807\u5f85\u6838\u5b9e\u7684\u9700\u62c9\u4e00\u624b\u539f\u9875\uff09\u3002'
    return {'updatedAt': now_str(), 'gzh': {'note': note, 'cols': cols}}


def esc_html(s):
    return (str(s or '')
            .replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            .replace('"', '&quot;'))


def inline_strong(s, main):
    parts = str(s or '').split('**')
    out = []
    for i, seg in enumerate(parts):
        if i % 2 == 1 and seg.strip():
            out.append('<strong style="color:%s;font-weight:800;">%s</strong>' % (main, esc_html(seg)))
        else:
            out.append(esc_html(seg))
    return ''.join(out)


def render_article_html(a, pal, labels, meta):
    main = pal['main']
    P = ('font-size:15px;color:#626262;text-align:justify;line-height:1.75;'
         'letter-spacing:1px;margin:0 0 13px;padding:0;')
    out = []
    out.append('<section style="max-width:680px;margin:0 auto;padding:24px 16px;'
               "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;"
               'font-size:15px;line-height:1.75;color:#626262;">')
    # 兜底排版同样不写标题/署名，保证两条渲染路径复制出来都是纯正文
    lede = (a.get('lede') or '').strip()
    if lede:
        out.append('<section style="background-color:%s;border-left:3px solid %s;'
                   'border-radius:0 6px 6px 0;padding:14px 16px;margin:0 0 26px;">' % (pal['ledeBg'], main))
        out.append('<p style="margin:0 0 8px;padding:0;font-size:12px;font-weight:800;'
                   'letter-spacing:2px;color:%s;line-height:1.6;">%s</p>' % (main, esc_html(labels.get('lede'))))
        out.append('<p style="margin:0;padding:0;font-size:14px;line-height:1.75;'
                   'letter-spacing:1px;text-align:justify;color:#46586f;">%s</p>' % inline_strong(lede, main))
        out.append('</section>')
    for sec in (a.get('sections') or []):
        h = (sec.get('h') or '').strip()
        if h:
            out.append('<h2 style="margin:26px 0 12px;padding:0;font-size:17px;font-weight:800;'
                       'color:%s;line-height:1.6;"><span style="display:inline-block;width:6px;height:16px;'
                       'background-color:%s;border-radius:3px;margin-right:10px;vertical-align:-2px;"></span>%s</h2>'
                       % (main, main, esc_html(h)))
        for p in (sec.get('p') or []):
            t = (p or '').strip()
            if t:
                out.append('<p style="%s">%s</p>' % (P, inline_strong(t, main)))
    src = (a.get('src') or '').strip()
    if src:
        out.append('<section style="background-color:%s;border-left:3px solid %s;'
                   'border-radius:0 6px 6px 0;padding:12px 16px;margin:26px 0 0;">' % (pal['srcBg'], pal['srcBar']))
        out.append('<p style="margin:0 0 6px;padding:0;font-size:12px;font-weight:800;'
                   'letter-spacing:2px;color:%s;line-height:1.6;">%s</p>' % (main, esc_html(labels.get('src'))))
        out.append('<p style="margin:0;padding:0;font-size:14px;line-height:1.75;letter-spacing:1px;'
                   'text-align:justify;color:#666666;">%s</p>' % esc_html(src))
        out.append('</section>')
    out.append('</section>')
    return ''.join(out)


def plain_text(a):
    rows = [a.get('title') or '', '', a.get('lede') or '']
    for sec in (a.get('sections') or []):
        rows.append('')
        if sec.get('h'):
            rows.append(sec['h'])
        for p in (sec.get('p') or []):
            rows.append(p)
    if a.get('src'):
        rows.append('')
        rows.append(a['src'])
    return '\n'.join([r for r in rows if r is not None])


def _md_inline(text):
    """Convert model markdown emphasis into the pack's [[highlight]] token."""
    t = str(text or '')
    t = re.sub(r'\*\*(.+?)\*\*', u'[[\\1]]', t)
    t = re.sub(r'__(.+?)__', u'[[\\1]]', t)
    t = re.sub(r'(?m)^\s{0,3}#{1,6}\s*', '', t)
    t = re.sub(r'(?m)^\s*[-*\u2022]\s+', u'\u00b7 ', t)
    t = t.replace('`', '')
    return t.strip()


def _render_pack_html(art, col, imgs):
    """Render with the approved sa/sb engine used by the daily publish pack."""
    code = 'AHP' if col in ('TOOL', 'SKILL') else 'JXY'
    color = '#b3202a' if code == 'AHP' else '#2f6fb5'
    clean = []
    for sec in (art.get('sections') or []):
        clean.append({'h': _md_inline(sec.get('h') or ''),
                      'p': [_md_inline(x) for x in (sec.get('p') or []) if str(x).strip()]})
    payload = {'title': art.get('title') or '', 'lede': _md_inline(art.get('lede') or ''),
               'sections': clean, 'src': art.get('src') or '',
               'code': code, 'col': col, 'color': color,
               'images': list(imgs or []), 'idy': 'X1'}
    script = os.path.join(os.path.dirname(BASE), '_daily', 'render_one.py')
    if not os.path.isfile(script):
        raise RuntimeError('render_one.py not found')
    proc = subprocess.run([_child_python(), script],
                          input=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                          capture_output=True, timeout=120)
    out = proc.stdout.decode('utf-8', 'ignore').strip()
    if proc.returncode != 0 or not out:
        raise RuntimeError('pack render failed: ' + proc.stderr.decode('utf-8', 'ignore')[:160])
    return out


def _wrap_pack(body_html, art, meta):
    # 正文不再带标题和署名：公众号编辑器里标题是独立字段，带进正文每次复制都要手删。
    # title / meta 仍保留在接口返回值里供预览与历史使用，只是不写进可复制正文。
    return ('<section style="max-width:680px;margin:0 auto;padding:24px 16px;background:#ffffff;'
            "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif;\">"
            '%s</section>' % body_html)


def _inject_images(html, urls):
    """Place project screenshots between sections, centred, before a heading."""
    def tag(u):
        return ('<p style="margin:20px 0 8px;padding:0;text-align:center;">'
                '<img src="%s" alt="" style="max-width:100%%;height:auto;display:block;'
                'margin:0 auto;border:1px solid #E6E9EF;border-radius:8px;"></p>'
                % esc_html(u))
    marks = []
    i = html.find('<h2')
    while i >= 0:
        marks.append(i)
        i = html.find('<h2', i + 3)
    if not marks:
        return html + ''.join(tag(u) for u in urls)
    # first image before the 1st heading, rest spread over later headings
    out, prev, idx = [], 0, 0
    for k, pos in enumerate(marks):
        out.append(html[prev:pos])
        if idx < len(urls):
            step = max(1, len(marks) // max(1, len(urls)))
            if k % step == 0 or k == 0:
                out.append(tag(urls[idx]))
                idx += 1
        prev = pos
    out.append(html[prev:])
    tail = ''.join(tag(u) for u in urls[idx:])
    return ''.join(out) + tail


# ---------- 项目配图：从 README / 原文页抓真实截图，不用生成图 ----------
FIG_SKIP = ('shields.io', 'badge', 'badgen', 'travis-ci', 'codecov', 'coveralls',
            'star-history', 'contrib.rocks', 'visitor', 'logo', 'icon',
            'avatar', 'emoji', 'sponsor', '.svg', 'githubassets.com',
            'hero', 'banner', 'header', '/cover')
FIG_HINT = ('screenshot', 'demo', 'example', 'usage', 'preview', 'result',
            'showcase', 'figure', 'workflow', 'pipeline',
            u'\u754c\u9762', u'\u793a\u4f8b', u'\u6f14\u793a', u'\u6548\u679c')


def _fig_ok(u):
    low = (u or '').lower()
    if not low.startswith('http'):
        return False
    if any(x in low for x in FIG_SKIP):
        return False
    return bool(re.search(r'\.(png|jpe?g|gif|webp)(\?|$)', low))


def _plain(s):
    s = re.sub(r'<[^>]+>', ' ', s or '')
    s = re.sub(r'[#*`>\-\[\]()!|]', ' ', s)
    return re.sub(r'\s+', ' ', s).strip()


def _fig_resolve(src, base):
    s = (src or '').strip().strip('<>').replace('\\', '/')
    if not s or s.startswith('data:'):
        return ''
    if s.startswith('./'):
        s = s[2:]
    if s.startswith('//'):
        s = 'https:' + s
    elif s.startswith('/') or not s.startswith('http'):
        # 相对路径按页面自身域名解析（GitHub 的 base 是 raw 域名，同样适用）
        s = urllib.parse.urljoin(base, s)
    return s


def _fig_add(out, seen, raw, alt, ctx, head, base):
    u = _fig_resolve(raw, base)
    if not u or not _fig_ok(u) or u in seen:
        return
    seen.add(u)
    out.append({'url': u, 'alt': _plain(alt)[:80],
                'ctx': _plain(ctx)[:220], 'head': _plain(head)[:60]})


def _fig_github(url, limit):
    m = re.match(r'https?://github\.com/([^/]+)/([^/?#]+)', url)
    if not m:
        return []
    owner, repo = m.group(1), m.group(2).replace('.git', '')
    md = ''
    # raw.githubusercontent 本机常被墙，走 api.github.com 取 README 原文
    try:
        api = 'https://api.github.com/repos/%s/%s/readme' % (owner, repo)
        req = urllib.request.Request(api, headers={'User-Agent': 'Mozilla/5.0',
                                                  'Accept': 'application/vnd.github.raw'})
        md = urllib.request.urlopen(req, timeout=20).read().decode('utf-8', 'replace')
    except Exception as e:
        log('[FIG] readme api failed %s: %s' % (repo[:20], str(e)[:80]))
        return []
    if not md.strip():
        return []
    base = 'https://raw.githubusercontent.com/%s/%s/main/' % (owner, repo)
    out, seen, head = [], set(), ''
    lines = md.split('\n')
    for i, line in enumerate(lines):
        hm = re.match(r'^\s{0,3}#{1,3}\s+(.+)', line)
        if hm:
            head = hm.group(1).strip()
        back = _plain(lines[i - 1]) if i else ''
        fwd_parts = []
        for t in lines[i + 1:i + 12]:
            p = _plain(t)
            if p:
                fwd_parts.append(p)
            if len(fwd_parts) >= 2:
                break
        near = (back + ' ' + ' '.join(fwd_parts)).strip()
        for mm in re.finditer(r'!\[([^\]]*)\]\(\s*([^)\s]+)', line):
            _fig_add(out, seen, mm.group(2), mm.group(1), near, head, base)
        for mm in re.finditer(r'<img([^>]*)>', line, re.I):
            attrs = mm.group(1)
            sm = re.search(r'(?:data-src|src)=["\']([^"\']+)', attrs, re.I)
            am = re.search(r'alt=["\']([^"\']*)', attrs, re.I)
            if sm:
                _fig_add(out, seen, sm.group(1), (am.group(1) if am else ''), near, head, base)
        for mm in re.finditer(r'<source[^>]+srcset=["\']([^"\']+)', line, re.I):
            _fig_add(out, seen, mm.group(1).split(' ')[0], '', near, head, base)
        if len(out) >= limit:
            break
    # 同一张图的 dark/light 双版本只留一份（优先 light）
    final, seen_norm = [], {}
    for x in out:
        name = x['url'].split('/')[-1].lower()
        key = re.sub(r'[-_](dark|light)', '', name)
        if key in seen_norm:
            if 'light' in name:
                final[seen_norm[key]] = x
            continue
        seen_norm[key] = len(final)
        final.append(x)
    return final[:limit]


_FIG_BAD = ('qrcode', 'qr_', '/qr', 'erweima', u'\u4e8c\u7ef4\u7801', 'logo', 'share',
            'weixin', 'weibo', 'icon', 'button', 'blank.gif', 'spacer', 'loading.gif',
            'red.png', 'jiucuo', '_lgo', 'wshare', 'scy_', 'tmp_pc', 'cas_icon',
            'moe_icon', 'top_logo', 'banner', 'btn_', 'oid=', 'nid=', 'counter', 'stat', 'zk.png')


def _fig_html(html, base, limit):
    out, seen = [], set()
    # 优先只看正文容器，避免抓到导航图标、二维码、页脚 logo
    body = html
    for pat in (r'id=["\']zoom["\']', r'class=["\'][^"\']*TRS_Editor', r'id=["\']content["\']',
                r'class=["\'][^"\']*(?:article|content|detail)[^"\']*["\']'):
        m0 = re.search(pat, html, re.I)
        if m0:
            body = html[m0.start():m0.start() + 200000]
            break
    m = re.search(r'<meta[^>]+(?:property|name)=["\']og:image["\'][^>]+content=["\']([^"\']+)',
                  html, re.I)
    if m and body is html:
        _fig_add(out, seen, m.group(1), '', '', '', base)
    for mm in re.finditer(r'<img([^>]*)>', body, re.I):
        attrs = mm.group(1)
        sm = re.search(r'(?:data-src|data-original|src)=["\']([^"\']+)', attrs, re.I)
        am = re.search(r'alt=["\']([^"\']*)', attrs, re.I)
        if not sm:
            continue
        src = sm.group(1)
        low = src.lower()
        if any(b in low for b in _FIG_BAD):
            continue
        wm = re.search(r'width=["\']?(\d+)', attrs, re.I)
        hm = re.search(r'height=["\']?(\d+)', attrs, re.I)
        if wm and int(wm.group(1)) < 220:
            continue
        if hm and int(hm.group(1)) < 120:
            continue
        around = body[max(0, mm.start() - 240):mm.end() + 240]
        _fig_add(out, seen, src, (am.group(1) if am else ''), _plain(around), '', base)
        if len(out) >= limit:
            break
    if not out:
        # 正文容器里没有图时，退回页面主图（og:image）
        m2 = re.search(r'<meta[^>]+(?:property|name)=["\']og:image["\'][^>]+content=["\']([^"\']+)',
                       html, re.I)
        if m2:
            _fig_add(out, seen, m2.group(1), '', '', '', base)
    return out[:limit]


def figures_for(url, limit=8):
    """真实项目图：从项目页/README 取，带上下文；不生成、不伪造。"""
    url = (url or '').strip()
    if not url.startswith('http'):
        return []
    try:
        if 'github.com' in url:
            # 仓库页整页图片（logo/装饰）不能当正文图，宁可这次不配
            return _fig_github(url, limit)
        html = HUB._http(url) if HUB is not None else ''
        return _fig_html(html, url, limit)
    except Exception as e:
        log('[FIG] %s -> %s' % (url[:60], str(e)[:100]))
        return []


def _proxy_img(u):
    """raw.githubusercontent 本机不可达，走可用镜像；微信侧也能抓到。"""
    if 'raw.githubusercontent.com' in u:
        return 'https://ghproxy.net/' + u
    return u


FIG_DIR = os.path.join(BASE, 'out', 'figs')


def make_fig_card(title, lines, tag=''):
    """原文没有可用配图时，用原文句子拼一张要点图（不改写文字，只做排版）。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:
        return ''
    W, H = 1200, 675
    try:
        im = Image.new('RGB', (W, H), (255, 255, 255))
        d = ImageDraw.Draw(im)

        def F(sz, bold=False):
            for p in ((r'C:\Windows\Fonts\msyhbd.ttc' if bold else r'C:\Windows\Fonts\msyh.ttc'),
                      r'C:\Windows\Fonts\simhei.ttf'):
                try:
                    if os.path.isfile(p):
                        return ImageFont.truetype(p, sz)
                except Exception:
                    pass
            return ImageFont.load_default()

        def wrap(text, font, maxw):
            rows, cur = [], u''
            for ch in text:
                if d.textlength(cur + ch, font=font) > maxw and cur:
                    rows.append(cur)
                    cur = ch
                else:
                    cur += ch
            if cur:
                rows.append(cur)
            return rows

        BLUE = (47, 111, 181)
        d.rectangle([0, 0, 12, H], fill=BLUE)
        tf = F(48, True)
        bf = F(29)
        trows = wrap(str(title or '')[:60], tf, W - 200)[:3]
        brows, used = [], 0
        for ln in (lines or []):
            if used >= 4:
                break
            rows = wrap(str(ln)[:150], bf, W - 190)[:2]
            brows.append(rows)
            used += 1
        total_h = len(trows) * 68 + 18 + 2 + 30 + sum(len(r) * 44 + 18 for r in brows)
        y = max(70, int((H - total_h) / 2))
        for row in trows:
            d.text((90, y), row, font=tf, fill=(24, 38, 56))
            y += 68
        y += 18
        d.line([90, y, W - 90, y], fill=(226, 232, 240), width=2)
        y += 30
        for rows in brows:
            for row in rows:
                d.text((90, y), row, font=bf, fill=(70, 78, 90))
                y += 44
            y += 18
        if not os.path.isdir(FIG_DIR):
            os.makedirs(FIG_DIR)
        h = hashlib.md5((str(title) + '|' + '|'.join(lines or [])).encode('utf-8')).hexdigest()[:12]
        dst = os.path.join(FIG_DIR, 'card_%s.jpg' % h)
        im.save(dst, 'JPEG', quality=90)
        return dst
    except Exception as e:
        log('[FIG] card failed: %s' % str(e)[:100])
        return ''


def _save_fig_local(u, referer=''):
    """下载项目图并转成 jpg 存本地：发布时引擎直接读这个文件上传公众号。

    微信公众号抓外链图经常失败（实测 errcode 15001），本地文件上传是可靠通道。
    """
    try:
        if not os.path.isdir(FIG_DIR):
            os.makedirs(FIG_DIR)
        h = hashlib.md5((u or '').encode('utf-8')).hexdigest()[:12]
        dst = os.path.join(FIG_DIR, 'fig_%s.jpg' % h)
        if os.path.isfile(dst) and os.path.getsize(dst) > 2000:
            return dst
        _hdrs = {'User-Agent': 'Mozilla/5.0'}
        if referer:
            _hdrs['Referer'] = referer   # 政府站图片常校验 Referer
        req = urllib.request.Request(_proxy_img(u), headers=_hdrs)
        raw = urllib.request.urlopen(req, timeout=25).read()
        tmp = dst + '.tmp'
        with open(tmp, 'wb') as f:
            f.write(raw)
        try:
            from PIL import Image
            Image.open(tmp).convert('RGB').save(dst, 'JPEG', quality=90)
            if os.path.isfile(tmp):
                os.remove(tmp)
        except Exception:
            os.replace(tmp, dst)
        return dst if (os.path.isfile(dst) and os.path.getsize(dst) > 1000) else ''
    except Exception as e:
        log('[FIG] local save failed %s: %s' % (str(u)[-40:], str(e)[:80]))
        return ''


def _bigrams(s):
    # 只对中文取二元组：英文按字符切会把 Zotero 碎成 Zo/ot/te，造成假匹配
    s = re.sub(r'[^\u4e00-\u9fff]+', '', s or '')
    return set(s[i:i + 2] for i in range(len(s) - 1))


def match_figures(sections, cands, min_score=0.16, min_overlap=4):
    """把图配到它真正在讲的那一节；匹配不上就不配，避免图文两张皮。"""
    used, out = set(), []
    for i, sec in enumerate(sections or []):
        txt = (sec.get('h') or '') + ' ' + ' '.join((sec.get('p') or [])[:3])
        bt = _bigrams(txt)
        if len(bt) < 6:
            continue
        tw = set(re.findall(r'[A-Za-z][A-Za-z0-9\-]{2,}', txt.lower()))
        best, best_score, best_ov = None, 0.0, []
        for j, c in enumerate(cands or []):
            if j in used:
                continue
            src = ' '.join([c.get('alt', ''), c.get('head', ''), c.get('ctx', '')])
            bs = _bigrams(src)
            ov = bt & bs if bs else set()
            cn = (len(ov) / float(max(8, min(len(bt), len(bs))))) if (bt and bs) else 0.0
            cw = set(re.findall(r'[A-Za-z][A-Za-z0-9\-]{2,}', src.lower()))
            en = len(tw & cw)
            score = cn + 0.08 * en
            ok = (cn >= min_score and len(ov) >= min_overlap) or (en >= 3 and cn >= 0.05)
            if ok and score > best_score:
                best_score, best, best_ov = score, j, sorted(ov)[:6]
        if best is not None:
            c = cands[best]
            used.add(best)
            cap = (c.get('alt') or c.get('head') or '').strip()
            out.append({'sec': i + 1, 'url': _proxy_img(c['url']),
                        'cap': (('图：' + cap) if cap else '')[:60],
                        'why': best_ov[:6]})
    return out


def build_article(req):
    c = CFG.get('create') or {}
    title = (req.get('title') or '').strip()
    acct = req.get('acct') or ''
    col = req.get('col') or ''
    src = req.get('src') or ''
    material = (req.get('material') or '').strip()
    if col == 'PROMO' and title and not material:
        art = build_promo_article(title, acct, col)
        log('promo reprint: %s blocks=%d imgs=%d' % (title[:24], art['blocks'], art['imgs']))
        return art
    if col == 'PROMO' and title:
        pr = _promo_hit(title)
        if pr:
            if not material:
                material = _promo_text(title)
                if material:
                    log('promo material: %d chars for %s' % (len(material), title[:24]))
            tpl = (CFG.get('create') or {}).get('promoSrcTpl')
            if tpl:
                src = _fmt(tpl, date=(pr.get('last') or '')[:10],
                           imgs=pr.get('imgs') or 0, all=pr.get('all') or 0)
    auto_topic = False
    if not title and material:
        title = re.split(r'[\r\n]', material)[0][:40]
    if not title:
        auto_topic = True
        title = (col or 'auto') + ' auto topic'
    instruction = (req.get('instruction') or '').strip()
    prev = (req.get('prev') or '').strip()
    if instruction and prev:
        head = c.get('reviseHead') or ''
        prompt = (head.replace('{acct}', acct).replace('{col}', col)
                  .replace('{instruction}', instruction).replace('{prev}', prev[:9000]))
        log('article revise: %s' % instruction[:60])
        txt = call_llm(prompt, int(c.get('maxTokens', 4000)),
                       temperature=c.get('temperature', 0.7))
        art = parse_json_loose(txt)
        if not art or not art.get('sections'):
            raise RuntimeError('revise returned empty sections')
        art.setdefault('title', title)
        d = art
        art = {
            'title': (d.get('title') or title).strip(),
            'lede': (d.get('lede') or '').strip(),
            'sections': [],
            'src': (d.get('src') or src).strip(),
        }
        for s0 in (d.get('sections') or []):
            if isinstance(s0, dict):
                ps = s0.get('p') or []
                if isinstance(ps, str):
                    ps = [ps]
                art['sections'].append({'h': (s0.get('h') or '').strip(),
                                        'p': [str(x) for x in ps]})
        pal_id = (c.get('paletteByCol') or {}).get(col) or c.get('defaultPalette') or '01'
        pals = c.get('palettes') or {}
        pal = pals.get(pal_id) or pals.get(c.get('defaultPalette')) or {
            'name': '', 'main': '#2563EB', 'ledeBg': '#EAF3FF',
            'srcBg': '#F7F9FC', 'srcBar': '#8FB6E8'}
        labels = c.get('labels') or {}
        meta2 = ' | '.join([x for x in [acct, col, time.strftime('%Y-%m-%d')] if x])
        imgs0 = req.get('images') or []
        if isinstance(imgs0, str):
            imgs0 = [imgs0]
        imgs0 = [str(x) for x in imgs0 if str(x).strip()][:3]
        if not imgs0:
            man = (CFG.get('gzh') or {}).get('manual') or {}
            for _c in (man.get('cols') or []):
                for _k in (_c.get('cands') or []):
                    if _k.get('t') == title and _k.get('images'):
                        imgs0 = [str(x) for x in _k['images']][:3]
                        break
                if imgs0:
                    break
        try:
            html2 = _wrap_pack(_render_pack_html(art, col, imgs0), art, meta2)
        except Exception as e:
            log('[WARN] pack typography fallback (revise): %s' % str(e)[:140])
            html2 = render_article_html(art, pal, labels, meta2)
            if imgs0:
                html2 = _inject_images(html2, imgs0)
        full2 = ('<!DOCTYPE html><html><head><meta charset="utf-8"><title>%s</title></head>'
                 '<body>%s</body></html>' % (esc_html(art['title']), html2))
        return {'title': art['title'], 'html': html2, 'full': full2,
                'text': plain_text(art), 'acct': acct, 'col': col,
                'palette': pal_id, 'paletteName': pal.get('name', ''),
                'ts': time.strftime('%Y-%m-%d %H:%M'), 'revised': True,
                'lede': art.get('lede') or '', 'src': art.get('src') or '',
                'sections': art.get('sections') or []}
    prompt = (c['promptHead'].replace('{title}', title).replace('{acct}', acct)
              .replace('{col}', col).replace('{src}', src))
    if material:
        prompt += ('\n\n' + (c.get('materialHead') or 'MATERIAL:') + '\n' + material[:6000])
        if col == 'PROMO' and c.get('promoHint'):
            prompt += '\n\n' + c['promoHint']
    if auto_topic:
        prompt += ('\n\n' + (c.get('autoTopicHead') or 'Pick the most valuable topic for this column today.'))
    # 示例学术号：先把真实项目截图（含上下文）摆给写稿模型，由它在相关小节打标记，
    # 避免"按顺序硬塞"造成图文两张皮。
    fig_cands = []
    if not (req.get('images') or []):
        _u = (req.get('url') or '').strip()
        if _u:
            fig_cands = figures_for(_u, 6)
            log('[FIG] cands=%d url=%s' % (len(fig_cands), _u[:60]))
    if fig_cands:
        _lines = []
        for _n, _f in enumerate(fig_cands, 1):
            _desc = ' / '.join([x for x in [_f.get('head'), _f.get('alt'), _f.get('ctx')] if x])[:150]
            _lines.append('%d. %s' % (_n, _desc or ('figure %d' % _n)))
        _src_word = u'项目 README' if col in ('TOOL', 'SKILL') else u'原文页面'
        prompt += ('\n\n【配图清单（真实取自' + _src_word + '，不是生成图）】\n' + '\n'.join(_lines)
                   + '\n插图规则：只有当某一节确实在讲这张图展示的内容时，才在该节第一段开头写 [[FIG:编号]]；'
                     '最多 3 处；宁可不用，绝对不要为了配图硬插，也不要编造图里没有的内容。')
    txt = call_llm(prompt, int(c.get('maxTokens', 4000)))
    try:
        d = parse_json_loose(txt)
    except Exception:
        d = {'title': title, 'lede': '', 'sections': [{'h': '', 'p': [txt.strip()]}], 'src': ''}
    if not isinstance(d, dict):
        d = {}
    art = {
        'title': (d.get('title') or title).strip(),
        'lede': (d.get('lede') or '').strip(),
        'sections': [],
        'src': (d.get('src') or '').strip(),
    }
    for s in (d.get('sections') or []):
        if isinstance(s, dict):
            ps = s.get('p') or []
            if isinstance(ps, str):
                ps = [ps]
            art['sections'].append({'h': (s.get('h') or '').strip(), 'p': [str(x) for x in ps]})
    if not art['sections']:
        raise RuntimeError('empty sections from model')
    pal_id = (c.get('paletteByCol') or {}).get(col) or c.get('defaultPalette') or '01'
    pals = c.get('palettes') or {}
    pal = pals.get(pal_id) or pals.get(c.get('defaultPalette')) or {
        'name': '', 'main': '#2563EB', 'ledeBg': '#EAF3FF', 'srcBg': '#F7F9FC', 'srcBar': '#8FB6E8'}
    labels = c.get('labels') or {}
    meta = ' | '.join([x for x in [acct, col, time.strftime('%Y-%m-%d')] if x])
    imgs = req.get('images') or []
    if isinstance(imgs, str):
        imgs = [imgs]
    imgs = [str(x) for x in imgs if str(x).strip()][:3]
    if not imgs:
        # fallback: the client may be running stale JS, or a cached candidate
        # predates the images field - look the screenshots up by headline.
        man = (CFG.get('gzh') or {}).get('manual') or {}
        for _c in (man.get('cols') or []):
            for _k in (_c.get('cands') or []):
                if _k.get('t') == title and _k.get('images'):
                    imgs = [str(x) for x in _k['images']][:3]
                    log('images recovered from config for: %s' % title[:24])
                    break
            if imgs:
                break
    # 按模型打的 [[FIG:n]] 标记落图：只放在它认为相关的那一节
    fig_plan = []
    for si, sec in enumerate(art['sections'], 1):
        hit = None
        for pi, para in enumerate(sec.get('p') or []):
            mm = re.search(r'\[\[FIG:(\d+)\]\]', para)
            if mm:
                hit = int(mm.group(1))
                sec['p'][pi] = re.sub(r'\s*\[\[FIG:\d+\]\]\s*', ' ', para).strip()
        if hit and 1 <= hit <= len(fig_cands) and not any(x['sec'] == si for x in fig_plan):
            cc = fig_cands[hit - 1]
            cap = (cc.get('alt') or cc.get('head') or '').strip()
            # 纯英文说明对中文读者没帮助，改用本节标题交代这张图在讲什么
            if not re.search(r'[\u4e00-\u9fff]', cap or ''):
                _sh = (art['sections'][si - 1].get('h') or '').strip()
                cap = ('本节「%s」对应的内容' % _sh) if _sh else '相关内容'
            _entry = {'sec': si, 'url': _proxy_img(cc['url']),
                      'cap': (('图：' + cap))[:70]}
            _lp = _save_fig_local(cc['url'], (req.get('url') or ''))
            if _lp:
                # 尺寸体检：计数器、图标常被伪装成 .png，宽度小于 400 的一律不要
                try:
                    from PIL import Image as _Im
                    with _Im.open(_lp) as _im:
                        if _im.size[0] < 320 or _im.size[1] < 160:
                            log('[FIG] skip tiny %dx%d %s' % (_im.size[0], _im.size[1], cc.get('url', '')[-28:]))
                            continue
                except Exception:
                    pass
                _entry['preview'] = _proxy_img(cc['url'])
                _entry['upload'] = _lp
            fig_plan.append(_entry)
            log('[FIG] sec %d <- #%d %s local=%s' % (si, hit, cc.get('url', '')[-36:], bool(_lp)))
    if fig_cands:
        log('[FIG] plan=%d cands=%d' % (len(fig_plan), len(fig_cands)))
    # 模型没打标记时，才退回严格的关键词匹配（阈值高，宁缺勿滥）
    if not fig_plan and fig_cands:
        fig_plan = match_figures(art['sections'], fig_cands, min_score=0.22, min_overlap=6)
        if fig_plan:
            log('[FIG] lexical fallback matched %d for %s' % (len(fig_plan), title[:24]))
    # 清掉模型可能遗留的标记
    for sec in art['sections']:
        sec['p'] = [re.sub(r'\s*\[\[FIG:\d+\]\]\s*', ' ', x).strip() for x in (sec.get('p') or [])]
    render_imgs = fig_plan if fig_plan else imgs
    try:
        html = _wrap_pack(_render_pack_html(art, col, render_imgs), art, meta)
        log('article rendered with pack typography (%s, scheme=%s)'
            % (col, 'sb' if col in ('TOOL', 'PROMO', 'HIRE') else 'sa'))
    except Exception as e:
        log('[WARN] pack typography fallback: %s' % str(e)[:160])
        html = render_article_html(art, pal, labels, meta)
        fallback_urls = [x.get('url') if isinstance(x, dict) else x for x in render_imgs]
        if fallback_urls:
            html = _inject_images(html, fallback_urls)
            log('article images injected: %d' % len(fallback_urls))
    # 去掉发布包专用的"复制这张图/下载"工具条，否则会跟着正文粘进公众号
    html = re.sub(r'<div class="figtool">.*?</div>', '', html, flags=re.S)
    full = ('<!DOCTYPE html><html><head><meta charset="utf-8"><title>%s</title></head><body>%s</body></html>'
            % (esc_html(art['title']), html))
    text = plain_text(art)
    return {'title': art['title'], 'html': html, 'full': full, 'text': text,
            'acct': acct, 'col': col, 'palette': pal_id, 'paletteName': pal.get('name', ''),
            'ts': time.strftime('%Y-%m-%d %H:%M'),
            'lede': art.get('lede') or '', 'src': art.get('src') or '',
            'sections': art.get('sections') or [],
            'imgs': len(render_imgs),
            'imgsList': [x.get('url') if isinstance(x, dict) else x for x in render_imgs]}


def build_script(req):
    s = CFG.get('script') or {}
    text = (req.get('text') or '').strip()
    url = (req.get('url') or '').strip()
    title = (req.get('title') or '').strip()
    note = (req.get('note') or '').strip()
    degraded = False
    from_topic = False
    instruction = (req.get('instruction') or '').strip()
    prev = (req.get('prev') or '').strip()
    if instruction and prev:
        s2 = CFG.get('script') or {}
        secs0 = req.get('seconds') or 40
        try:
            secs0 = int(secs0)
        except Exception:
            secs0 = 40
        head = (s2.get('reviseHead') or '').replace('{minchars}', str(secs0 * 4)) \
            .replace('{maxchars}', str(int(secs0 * 5.5)))
        prompt0 = head.replace('{instruction}', instruction).replace('{prev}', prev[:4000])
        txt0 = call_llm(prompt0, int(s2.get('maxTokens', 1600)), temperature=0.8)
        txt0 = (txt0 or '').strip()
        if not txt0:
            raise RuntimeError('revise returned empty script')
        log('script revise: %s' % instruction[:60])
        return {'text': txt0, 'platform': req.get('platform') or u'抖音+视频号',
                'seconds': secs0, 'chars': len(txt0),
                'minChars': secs0 * 4, 'maxChars': secs0 * 5,
                'trimmed': False, 'ts': now_str(), 'degraded': False,
                'fromTopic': False, 'revised': True, 'title': title,
                'source': 'revise'}
    if not text and url:
        if not text:
            try:
                text = fetch_url_text(url)
            except Exception as e:
                log('[WARN] link fetch failed: %s' % str(e)[:140])
                text = ''
            bad = (not text) or len(text) < 40 or (u'\u4f60\u8bbf\u95ee\u7684\u9875\u9762\u4e0d\u89c1\u4e86' in text)
            if bad:
                if title:
                    from_topic = True
                    text = (u'\u7b14\u8bb0\u6807\u9898\uff1a' + title
                            + ((u'\n' + note) if note else ''))
                    log('[WARN] link body blocked, fallback to topic title')
                else:
                    degraded = True
                    text = ('ONLY_LINK: ' + url + '\n(link body could not be fetched)')
    if not text:
        raise RuntimeError('text is required')
    platform = req.get('platform') or u'\u6296\u97f3+\u89c6\u9891\u53f7'
    secs = req.get('seconds') or 40
    try:
        secs_n = int(secs)
    except Exception:
        secs_n = 40
    minc = secs_n * 4
    maxc = int(secs_n * 5.5)
    prompt = (s['promptHead']
              .replace('{platform}', str(platform))
              .replace('{seconds}', str(secs_n))
              .replace('{minchars}', str(minc))
              .replace('{maxchars}', str(maxc))
              .replace('{text}', text[:5000]))
    if degraded:
        hint = s.get('degradedHint') or ''
        if hint:
            prompt = prompt + '\n\n' + hint
    if from_topic:
        hint = s.get('topicHint') or ''
        if hint:
            prompt = prompt + '\n\n' + hint
    txt = call_llm(prompt, int(s.get('maxTokens', 1600)), temperature=s.get('temperature', 0.85))
    txt = (txt or '').strip()
    if not txt:
        raise RuntimeError('empty script')
    trimmed = False
    if len(txt) > maxc:
        parts = re.split(u'(?<=[\u3002\uff01\uff1f!?\uff1b;\n])', txt)
        kept, total = [], 0
        for one in parts:
            if not one.strip():
                continue
            if total + len(one) > maxc and kept:
                break
            kept.append(one)
            total += len(one)
        if kept:
            txt = ''.join(kept).strip()
            trimmed = True
    return {'text': txt, 'platform': platform, 'seconds': secs_n,
            'chars': len(txt), 'minChars': minc, 'maxChars': maxc, 'trimmed': trimmed,
            'ts': now_str(), 'degraded': degraded, 'fromTopic': from_topic,
            'title': title,
            'source': ('topic' if from_topic else
                       ('url' if url and text and not degraded else
                        ('link-only' if degraded else 'text')))}


# ---------------- 今日热榜（last30days-cn） ----------------
L30_DIR = os.path.join(os.path.dirname(BASE), 'last30days-cn')
HOT_CACHE = os.path.join(BASE, 'data', 'hot.json')
HOT_TTL = 600          # 10 分钟内重复打开直接读缓存


def _l30_py():
    for c in (PY_PW, sys.executable):
        if c and os.path.isfile(c):
            return c
    return 'python'


def hot_board(force=False, q='', limit=20):
    """跑 last30days-cn 的 --hot，返回 6 个平台的热榜。

    技能本身只用标准库、单次 1 秒左右；这里还加了一层 10 分钟缓存，
    免得每次进页面都把 6 个榜单重新抓一遍。
    """
    if not q and not force and os.path.isfile(HOT_CACHE):
        try:
            with io.open(HOT_CACHE, encoding='utf-8') as f:
                c = json.load(f)
            if time.time() - float(c.get('_ts') or 0) < HOT_TTL and c.get('boards'):
                c['cached'] = True
                return c
        except Exception:
            pass

    script = os.path.join(L30_DIR, 'scripts', 'last30days.py')
    if not os.path.isfile(script):
        return {'ok': False, 'error': '没找到热榜程序：%s' % script}

    cmd = [_l30_py(), script, '--hot', '--hot-limit', str(int(limit)), '--emit', 'json']
    if q:
        cmd.append(q)
    env = dict(os.environ)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    try:
        pr = subprocess.run(cmd, cwd=L30_DIR, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=180, env=env,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': '热榜抓取超时（180 秒）'}
    out = (pr.stdout or b'').decode('utf-8', 'replace')
    i = out.find('{')
    if i < 0:
        err = (pr.stderr or b'').decode('utf-8', 'replace')[-200:]
        return {'ok': False, 'error': '热榜没输出：%s' % (err or out[-160:])}
    try:
        d = json.loads(out[i:])
    except Exception as e:
        return {'ok': False, 'error': '热榜返回解析失败：%s' % str(e)[:120]}

    d['ok'] = True
    d['cached'] = False
    if not q:
        try:
            tmp = HOT_CACHE + '.tmp'
            with io.open(tmp, 'w', encoding='utf-8') as f:
                json.dump(dict(d, _ts=time.time()), f, ensure_ascii=False)
            os.replace(tmp, HOT_CACHE)
        except Exception as e:
            log('[HOT] 写缓存失败 %s' % str(e)[:100])
    return d


def build_dashboard():
    _dp = next((p for p in _DASH_CANDIDATES if os.path.isfile(p)), DASH_PATH)
    if not os.path.isfile(_dp):
        raise RuntimeError('dashboard index.json not found, tried: %s' % ', '.join(_DASH_CANDIDATES))
    with io.open(_dp, encoding='utf-8') as f:
        d = json.load(f)
    days = d.get('days') or []
    if not days:
        # 还没有任何采集数据：返回结构一致的空对象，让页面显示空状态而不是报错
        return {'updatedAt': d.get('updatedAt') or '',
                'latest': '', 'first': '', 'days': 0,
                'accounts': [], 'platforms': [],
                'platformNames': CFG.get('platformNames') or {},
                'raw': [], 'accMeta': {},
                'empty': True,
                'hint': ('还没有采集数据。把每日快照放进 dashboard/data/daily/ '
                         '后执行 python dashboard/scripts/build_data.py')}
    acc = {}
    order = []
    for day in days:
        for a in (day.get('accounts') or []):
            k = a.get('accountId') or a.get('accountName')
            if k not in acc:
                acc[k] = {'name': a.get('accountName') or '', 'p': a.get('platform') or '', 'pts': []}
                order.append(k)
            if a.get('fansTotal') is not None:
                acc[k]['pts'].append([day.get('date') or '', int(a['fansTotal']), a.get('fansNet')])
    accounts = []
    for k in order:
        v = acc[k]
        pts = v['pts'][-7:]
        last = v['pts'][-1] if v['pts'] else None
        accounts.append({'n': v['name'], 'p': v['p'],
                         'f': last[1] if last else None,
                         'net': last[2] if last else None,
                         'date': last[0] if last else '',
                         'p7': [{'d': x[0], 'f': x[1]} for x in pts]})
    accounts.sort(key=lambda x: -(x['f'] if x['f'] is not None else -1))
    pf = {}
    for a in accounts:
        if a['f'] is None:
            continue
        rec = pf.setdefault(a['p'], {'p': a['p'], 'f': 0, 'cnt': 0})
        rec['f'] += a['f']
        rec['cnt'] += 1
    platforms = sorted(pf.values(), key=lambda x: -x['f'])
    acc_meta = {}
    try:
        ap = os.path.join(os.path.dirname(BASE), 'ql-dashboard', 'data', 'accounts.json')
        if os.path.isfile(ap):
            with io.open(ap, encoding='utf-8') as f:
                am = json.load(f)
            for a in (am.get('accounts') or []):
                acc_meta[a.get('id')] = {'name': a.get('name') or '', 'p': a.get('platform') or ''}
    except Exception as e:
        log('[WARN] accounts.json: %s' % str(e)[:120])
    return {'updatedAt': d.get('updatedAt') or '',
            'latest': days[-1].get('date') or '',
            'first': days[0].get('date') or '',
            'days': len(days),
            'accounts': accounts,
            'platforms': platforms,
            'platformNames': CFG.get('platformNames') or {},
            'raw': days,
            'accMeta': acc_meta}


def serve_static(name):
    # 浏览器把中文文件名 percent-encode 了，这里先还原，否则中文路径永远 404
    try:
        name = urllib.parse.unquote(name)
    except Exception:
        pass
    if name in ('/index.html', '/'):
        p = os.path.join(BASE, 'index.html')
    elif name == '/topics-data.json':
        p = os.path.join(BASE, 'topics-data.json')
    elif name.startswith('/data/'):
        # live dashboard data lives in the sibling ql-dashboard project;
        # without this the page silently falls back to a stale inline snapshot.
        rel = name[len('/data/'):].replace('\\', '/')
        if '..' in rel:
            return None
        p = os.path.join(os.path.dirname(BASE), 'ql-dashboard', 'data', rel.replace('/', os.sep))
    elif name.startswith('/out/covers/'):
        rel = name[len('/out/covers/'):].replace('\\', '/')
        if '..' in rel:
            return None
        p = os.path.join(BASE, 'out', 'covers', rel.replace('/', os.sep))
    elif name.startswith('/out/shots/'):
        rel = name[len('/out/shots/'):].replace('\\', '/')
        if '..' in rel:
            return None
        p = os.path.join(BASE, 'out', 'shots', rel.replace('/', os.sep))
    elif name.startswith('/out/promo/'):
        rel = name[len('/out/promo/'):].replace('\\', '/')
        if '..' in rel:
            return None
        p = os.path.join(BASE, 'out', 'promo', rel.replace('/', os.sep))
    elif name.startswith('/out/cards/'):
        rel = name[len('/out/cards/'):].replace('\\', '/')
        if '..' in rel:
            return None
        p = os.path.join(CARD_ROOT, rel.replace('/', os.sep))
    elif name.startswith('/out/ai/'):
        rel = name[len('/out/ai/'):].replace('\\', '/')
        if '..' in rel:
            return None
        p = os.path.join(AI_OUT, rel.replace('/', os.sep))
    elif name.startswith('/out/pkg/'):
        rel = name[len('/out/pkg/'):].replace('\\', '/')
        if '..' in rel:
            return None
        p = os.path.join(os.path.dirname(BASE), u'公众号每日发布包', rel.replace('/', os.sep))
    elif name.startswith('/out/figs/'):
        rel = name[len('/out/figs/'):].replace('\\', '/')
        if '..' in rel:
            return None
        p = os.path.join(FIG_DIR, rel.replace('/', os.sep))
    else:
        return None
    if os.path.isfile(p):
        with open(p, 'rb') as f:
            return f.read()
    return None


def pub_alive():
    try:
        with urllib.request.urlopen(PUB_BASE + '/api/state', timeout=1.2) as r:
            return r.status == 200
    except Exception:
        return False


def pub_start():
    """按需拉起发布引擎（Node），用户不用另外开一个程序。"""
    if pub_alive():
        return True
    if not os.path.isdir(PUB_DIR):
        log('[WARN] pub engine dir missing: %s' % PUB_DIR)
        return False
    node = os.path.join(NODE_DIR, 'node.exe') if NODE_DIR else 'node'
    env = dict(os.environ)
    env.pop('ELECTRON_RUN_AS_NODE', None)
    kw = {}
    if os.name == 'nt':
        kw['creationflags'] = 0x08000000  # CREATE_NO_WINDOW
    try:
        subprocess.Popen([node, 'server.js'], cwd=PUB_DIR,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=env, **kw)
        log('[PUB] engine starting: %s' % PUB_DIR)
    except Exception as e:
        log('[WARN] pub engine start failed: %s' % e)
        return False
    for _ in range(30):
        time.sleep(0.4)
        if pub_alive():
            log('[PUB] engine ready on %d' % PUB_PORT)
            return True
    return False


def pub_call(method, sub, body=None, timeout=120):
    """把 /api/pub/xxx 转给发布引擎的 /api/xxx。"""
    if not pub_alive() and not pub_start():
        return None, '发布引擎未就绪（目录：%s）' % PUB_DIR
    url = PUB_BASE + '/api' + sub
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode('utf-8', 'replace')
            return (json.loads(raw) if raw.strip() else {}), None
    except Exception as e:
        return None, '%s: %s' % (type(e).__name__, str(e)[:160])


class H(BaseHTTPRequestHandler):
    server_version = 'nmc/1.0'

    def log_message(self, fmt, *args):
        pass

    def _cors(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, DELETE, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Access-Control-Allow-Private-Network', 'true')

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def _derive_accounts(self, dash):
        """从 index.json 反推账号与平台清单，省得用户还要手写 accounts.json。"""
        pf_order = ['wechat_mp', 'channels', 'xiaohongshu', 'douyin', 'zhihu']
        colors = {'wechat_mp': '#07C160', 'channels': '#FA9D3B',
                  'xiaohongshu': '#FF2442', 'douyin': '#161823', 'zhihu': '#0084FF'}
        names = CFG.get('platformNames') or {}
        days = []
        fp = os.path.join(dash, 'index.json')
        if os.path.isfile(fp):
            try:
                with io.open(fp, encoding='utf-8') as f:
                    days = (json.load(f).get('days') or [])
            except Exception:
                days = []
        accs, pfs = {}, {}
        for d in days:
            for a in (d.get('accounts') or []):
                aid = a.get('accountId') or a.get('accountName')
                if not aid:
                    continue
                pf = a.get('platform') or ''
                accs[aid] = {'id': aid, 'name': a.get('accountName') or aid, 'platform': pf}
                if pf and pf not in pfs:
                    pfs[pf] = {'key': pf, 'name': names.get(pf) or pf,
                               'color': colors.get(pf, '#6b7280')}
        order = sorted(pfs, key=lambda k: pf_order.index(k) if k in pf_order else 99)
        return {'platforms': [pfs[k] for k in order],
                'accounts': sorted(accs.values(), key=lambda x: x['id'])}

    def _dash_data(self, path):
        """把 dashboard/data/ 下的文件映射到前端请求的 /data/xxx.json。"""
        dash = os.path.join(BASE, 'dashboard', 'data')
        name = os.path.basename(path or '')
        fp = os.path.join(dash, name)
        if os.path.isfile(fp):
            try:
                with io.open(fp, encoding='utf-8') as f:
                    return self._json(json.load(f))
            except Exception as e:
                log('[WARN] dash data %s: %s' % (name, str(e)[:80]))
        if name == 'index.json':
            return self._json({'updatedAt': '', 'days': []})
        if name == 'accounts.json':
            return self._json(self._derive_accounts(dash))
        return self._json(None)

    def do_GET(self):
        path = self.path.split('?', 1)[0]
        if path.startswith('/api/hub/'):
            return self._hub_get(path)
        if path.startswith('/api/pub/'):
            qs = urllib.parse.urlparse(self.path).query
            sub = path[len('/api/pub'):] + (('?' + qs) if qs else '')
            return self._pub('GET', sub)
        if path == '/api/hub/transcript/status':
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return self._json(extract_status((qs.get('id') or [''])[0]))
        if path == '/api/ai':
            return self._json(ai_public())
        if path == '/api/search':
            qs = urllib.parse.urlparse(self.path).query
            q = urllib.parse.parse_qs(qs)
            return self._json(search_items((q.get('q') or [''])[0],
                                           int((q.get('limit') or ['30'])[0] or 30)))
        if path == '/api/content/log':
            qs = urllib.parse.urlparse(self.path).query
            q = urllib.parse.parse_qs(qs)
            month = (q.get('month') or [''])[0]
            topic = (q.get('topic') or [''])[0]
            pf = (q.get('platform') or [''])[0]
            if not os.path.isfile(CLOG):
                return self._json({'items': [], 'stats': {}, 'error': 'no ledger'})
            try:
                with io.open(CLOG, encoding='utf-8') as f:
                    d = json.load(f)
            except Exception as e:
                return self._json({'error': str(e)[:200]}, 500)
            items = d.get('items') or []
            if month:
                items = [x for x in items if (x.get('publishAt') or '').startswith(month)]
            if topic:
                items = [x for x in items if x.get('topic') == topic]
            if pf:
                items = [x for x in items if x.get('platform') == pf]
            agg = {}
            for x in items:
                k = x.get('topic') or '其他'
                row = agg.setdefault(k, {'topic': k, 'posts': 0, 'views': 0})
                row['posts'] += 1
                row['views'] += int((x.get('metrics') or {}).get('views') or 0)
            stats = sorted(agg.values(), key=lambda r: -r['views'])
            topics = sorted({x.get('topic') for x in (d.get('items') or []) if x.get('topic')})
            return self._json({'items': items, 'stats': stats, 'topics': topics,
                               'updatedAt': d.get('updatedAt'), 'count': len(items)})
        if path == '/api/topic/borrow/job':
            qs = urllib.parse.urlparse(self.path).query
            q = urllib.parse.parse_qs(qs)
            return self._json(borrow_album_status((q.get('job') or [''])[0]))
        if path == '/api/rewrite/job':
            qs = urllib.parse.urlparse(self.path).query
            q = urllib.parse.parse_qs(qs)
            return self._json(rewrite_status((q.get('job') or [''])[0]))
        if path == '/api/borrow/img':
            qs = urllib.parse.urlparse(self.path).query
            q = urllib.parse.parse_qs(qs)
            jid = (q.get('job') or [''])[0]
            try:
                idx = int((q.get('i') or ['0'])[0])
            except Exception:
                idx = 0
            job = BORROW_JOBS.get(jid) or {}
            files = job.get('files') or []
            if not (1 <= idx <= len(files)) or not files[idx - 1]:
                return self._json({'error': 'not found'}, 404)
            fp = files[idx - 1]
            try:
                with open(fp, 'rb') as f:
                    dd = f.read()
            except Exception:
                return self._json({'error': 'read failed'}, 404)
            head = dd[:16].lower()
            ct = 'image/jpeg'
            if head[:4] == b'riff':
                ct = 'image/webp'
            elif head[:4] == b'\x89png':
                ct = 'image/png'
            elif head[:6] in (b'gif87a', b'gif89a'):
                ct = 'image/gif'
            self.send_response(200)
            self.send_header('Content-Type', ct)
            self.send_header('Cache-Control', 'public, max-age=604800')
            self.send_header('Content-Length', str(len(dd)))
            self.end_headers()
            self.wfile.write(dd)
            return
        if path == '/api/img':
            qs = urllib.parse.urlparse(self.path).query
            q = urllib.parse.parse_qs(qs)
            u = (q.get('u') or [''])[0]
            if not u.startswith('http'):
                return self._json({'error': 'bad url'}, 400)
            # 先看本地是否已存（用户要求：封面落地本地，不只存链接）
            _lf = cover_local_path(u)
            if _lf:
                try:
                    with open(_lf, 'rb') as f:
                        _d = f.read()
                    _ct = 'image/png' if _d[:4] == b'\x89PNG' else (
                        'image/webp' if _d[:4] == b'RIFF' else 'image/jpeg')
                    self.send_response(200)
                    self.send_header('Content-Type', _ct)
                    self.send_header('Cache-Control', 'public, max-age=604800')
                    self.send_header('Content-Length', str(len(_d)))
                    self.end_headers()
                    self.wfile.write(_d)
                    return
                except Exception:
                    pass
            try:
                _h = (urllib.parse.urlparse(u).hostname or '').lower()
                if 'qpic.cn' in _h or _h.endswith('weixin.qq.com'):
                    _ref = 'https://mp.weixin.qq.com/'   # mmbiz 只认自家 referer
                elif 'xhscdn' in _h or 'xiaohongshu' in _h:
                    _ref = 'https://www.xiaohongshu.com/'
                else:
                    _ref = 'https://www.douyin.com/'
                req = urllib.request.Request(u, headers={
                    'User-Agent': SEARCH_UA,
                    'Referer': _ref,
                    'Accept': 'image/avif,image/webp,image/*,*/*;q=0.8'})
                # 图床直连可通；服务进程可能继承了失效的系统代理变量，显式绕过
                _op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                try:
                    data = _op.open(req, timeout=20).read()
                except Exception:
                    data = urllib.request.urlopen(req, timeout=20).read()
                ct = 'image/jpeg'
                if data[:4] == b'\x89PNG':
                    ct = 'image/png'
                elif data[:4] == b'RIFF':
                    ct = 'image/webp'
                self.send_response(200)
                self.send_header('Content-Type', ct)
                self.send_header('Cache-Control', 'public, max-age=86400')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            except Exception as e:
                log('[WARN] img proxy: %s' % str(e)[:80])
                # 404 instead of a 1x1 png: the cards rely on img.onerror to swap in a
                # placeholder, and a transparent 200 kept the broken box on screen.
                self.send_response(404)
                self.send_header('Content-Type', 'image/png')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
        if path == '/api/hot':
            qs = self.path.split('?', 1)[1] if '?' in self.path else ''
            q = ''
            force = False
            for kv in qs.split('&'):
                if kv.startswith('q='):
                    q = urllib.parse.unquote(kv.split('=', 1)[1])
                elif kv.startswith('force='):
                    force = kv.split('=', 1)[1] in ('1', 'true', 'yes')
            try:
                return self._json(hot_board(force=force, q=q))
            except Exception as e:
                log('[ERR] hot %s: %s' % (type(e).__name__, str(e)[:300]))
                return self._json({'ok': False, 'error': str(e)[:300]}, 502)
        if path == '/api/home/summary':
            return self._json(home_summary())
        if path == '/api/health':
            return self._json({'ok': True, 'time': now_str()})
        if path == '/api/dashboard':
            try:
                return self._json(build_dashboard())
            except Exception as e:
                print('[ERR] dashboard', type(e).__name__, str(e)[:300])
                log('[ERR] dashboard %s: %s' % (type(e).__name__, str(e)[:300]))
                return self._json({'error': type(e).__name__ + ': ' + str(e)[:300]}, 502)
        if path == '/api/topics':
            qs = self.path.split('?', 1)[1] if '?' in self.path else ''
            platform = ''
            force = False
            for kv in qs.split('&'):
                if kv.startswith('platform='):
                    platform = kv.split('=', 1)[1]
                elif kv.startswith('force='):
                    force = kv.split('=', 1)[1] in ('1', 'true', 'yes')
            try:
                if platform in ('xhs', 'video', 'video2'):
                    cp = _cache_path('%s.json' % platform)
                    d = None if force else read_cache(cp, 1800)
                    if d is None:
                        d = {'xhs': build_xhs, 'video': build_video,
                             'video2': build_video2}[platform]()
                        write_cache(cp, d)
                        d['cached'] = False
                    else:
                        d = dict(d)
                        d['cached'] = True
                    blk = d.get(platform) or {}
                    limit = 0   # 0 = 全部展示，不再只给 TOP N
                    if platform == 'xhs':
                        groups = []
                        dropped = 0
                        for grp in (blk.get('groups') or []):
                            its = grp.get('items') or []
                            kept, _rst = _topic_filter('xhs', its, limit)
                            dropped += len(its) - len(kept)
                            if kept:
                                g2 = dict(grp)
                                g2['items'] = kept
                                groups.append(g2)
                        blk = dict(blk)
                        flat = [x for g in groups for x in (g.get('items') or [])]
                        _ni = blk.get('newItems') or []
                        if _ni:
                            _keys = set((x.get('url') or x.get('t')) for x in _ni)
                            _rest = [x for x in flat if (x.get('url') or x.get('t')) not in _keys]
                            blk['groups'] = ([{'tag': u'\u4eca\u65e5\u65b0\u589e',
                                               'count': len(_ni), 'items': _ni}] + _tag_groups(_rest)
                                             if _rest else [{'tag': u'\u4eca\u65e5\u65b0\u589e',
                                                             'count': len(_ni), 'items': _ni}])
                        else:
                            blk['groups'] = _groups_with_today(flat, 'new') if flat else []
                        blk['byAccount'] = groups
                        blk['fresh'] = 0
                        blk['exhausted'] = (not groups)
                        d['xhs'] = blk
                    else:
                        items = blk.get('items') or []
                        if items:
                            kept, reset = _topic_filter(platform, items, limit)
                            blk = dict(blk)
                            blk['items'] = kept
                            blk['shown'] = len(blk['items'])
                            blk['fresh'] = 0
                            blk['exhausted'] = False
                            _flag = 'new' if platform == 'video' else 'today'
                            blk['groups'] = _groups_with_today(blk['items'], _flag) if blk['items'] else []
                            d[platform] = blk
                    return self._json(d)
                if platform == 'video2':
                    cp = _cache_path('video2.json')
                    d = None if force else read_cache(cp, 1800)
                    if d is None:
                        d = build_video2()
                        write_cache(cp, d)
                        d['cached'] = False
                    else:
                        d = dict(d)
                        d['cached'] = True
                    blk = dict(d.get('video2') or {})
                    if blk.get('items'):
                        blk['groups'] = _groups_with_today(blk['items'], 'today')
                    d = dict(d)
                    d['video2'] = blk
                    return self._json(d)
                if platform == 'xhs':
                    cp = _cache_path('xhs.json')
                    d = None if force else read_cache(cp, XHS_TTL)
                    if d is None:
                        d = build_xhs()
                        write_cache(cp, d)
                        d['cached'] = False
                    else:
                        d = dict(d)
                        d['cached'] = True
                    return self._json(d)
                if platform == 'gzh':
                    name = 'gzh-%s.json' % datetime.date.today().isoformat()
                    cp = _cache_path(name)
                    prev = read_cache(cp, None)
                    # gzh result is valid for the whole day: one generation per day
                    d = None if force else prev
                    if d is None:
                        avoid = []
                        if force and prev:
                            try:
                                for c in ((prev.get('gzh') or {}).get('cols') or []):
                                    for k in (c.get('cands') or []):
                                        if k.get('t'):
                                            avoid.append(k['t'])
                            except Exception:
                                avoid = []
                        d = build_gzh(avoid=avoid)
                        write_cache(cp, d)
                        cleanup_gzh_cache(name)
                        d['cached'] = False
                        d['avoided'] = len(avoid)
                    else:
                        d = dict(d)
                        d['cached'] = True
                    g = dict(d.get('gzh') or {})
                    cols = _topic_filter_cols(_drop_stale_cands(g.get('cols') or []))
                    g['cols'] = cols
                    d['gzh'] = g
                    return self._json(d)
                return self._json({'error': 'unknown platform'}, 400)
            except Exception as e:
                msg = '%s: %s' % (type(e).__name__, str(e)[:300])
                log('[ERR] %s %s' % (platform, msg))
                # 未配置飞书 / lark-cli 缺失属于「没装东西」，不是服务坏了：
                # 返回 200 + 空结构 + 中文提示，避免页面控制台一片 502 吓人
                low = msg.lower()
                soft = any(k in low for k in ('lark-cli', 'no output', 'notexist',
                                              'config.json', 'token', '没有缓存',
                                              '没有可用模型', '内置配置为空'))
                if soft:
                    print('[INFO] %s 暂无数据（未配置飞书或 lark-cli）' % platform)
                    empty = {'total': 0, 'groups': [], 'items': [], 'cols': [],
                             'cands': [], 'addedToday': 0, 'windowTotal': 0,
                             'manual': False, 'empty': True}
                    body = {'updatedAt': now_str(), 'empty': True,
                            'hint': (('公众号选题由模型生成，当前没有可用的模型接口：'
                                      '在「AI 设置」里填 baseUrl / apiKey / model 后即可。')
                                     if '模型' in msg else
                                     ('选题数据来自飞书多维表。当前没有读取到数据：'
                                      '请在 config.json 里填 feishu.baseToken / tableId，'
                                      '并确保 lark-cli 可用（详见 README「可选组件」）。')),
                            'error': msg}
                    body[platform or 'xhs'] = empty
                    return self._json(body)
                print('[ERR]', platform, msg)
                return self._json({'error': msg}, 502)
        # 看板前端固定请求这几个文件
        if path in ('/data/index.json', '/data/accounts.json',
                    '/data/goals.json', '/data/topics.json'):
            return self._dash_data(path)
        data = serve_static(path)
        if data is None:
            return self._json({'error': 'not found'}, 404)
        self.send_response(200)
        if path.endswith('.png'):
            ctype = 'image/png'
        elif path.endswith('.jpg') or path.endswith('.jpeg'):
            ctype = 'image/jpeg'
        elif path.endswith('.html') or path == '/':
            ctype = 'text/html; charset=utf-8'
        else:
            ctype = 'application/json; charset=utf-8'
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self._cors()
        self.end_headers()
        self.wfile.write(data)

    def _pub(self, method, sub, body=None):
        try:
            to = 300 if '/check' in sub else 120
            out, err = pub_call(method, sub, body, timeout=to)
            if err:
                log('[PUB] %s %s -> %s' % (method, sub, err))
                return self._json({'ok': False, 'error': err}, 502)
            return self._json(out)
        except Exception as e:
            import traceback
            log('[ERR] pub %s %s: %s\n%s' % (method, sub, type(e).__name__, traceback.format_exc()[-600:]))
            return self._json({'ok': False, 'error': '%s: %s' % (type(e).__name__, str(e)[:200])}, 500)

    def _pub_upload(self):
        """浏览器上传媒体文件到本地磁盘，返回绝对路径给发布引擎用（浏览器拿不到本地路径）。"""
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        name = os.path.basename((qs.get('name') or ['file'])[0]) or 'file'
        name = re.sub(r'[\\/:*?"<>|]', '_', name)
        n = int(self.headers.get('Content-Length') or 0)
        if not n:
            return self._json({'ok': False, 'error': '空文件'}, 400)
        try:
            os.makedirs(PUB_UP, exist_ok=True)
            dst = os.path.join(PUB_UP, '%d_%s' % (int(time.time() * 1000), name))
            left = n
            with open(dst, 'wb') as f:
                while left > 0:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            log('[PUB] upload %s (%d bytes)' % (name, n))
            return self._json({'ok': True, 'path': dst, 'size': n, 'name': name})
        except Exception as e:
            log('[WARN] pub upload: %s %s' % (type(e).__name__, str(e)[:160]))
            return self._json({'ok': False, 'error': str(e)[:200]}, 500)

    def do_DELETE(self):
        path = self.path.split('?', 1)[0]
        if path.startswith('/api/pub/'):
            return self._pub('DELETE', path[len('/api/pub'):])
        return self._json({'error': 'not found'}, 404)

    def _hub_get(self, path):
        if HUB is None:
            return self._json({'error': 'hub module unavailable'}, 500)
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            q = (qs.get('q') or [''])[0]
            if path == '/api/hub/list':
                return self._json({'ok': True, 'items': HUB.list_items(
                    (qs.get('kind') or [''])[0], q, int((qs.get('limit') or ['120'])[0]))})
            if path == '/api/hub/doc':
                return self._json(HUB.get((qs.get('id') or [''])[0]))
            if path == '/api/hub/analyze/status':
                return self._json(extract_status((qs.get('id') or [''])[0]))
            if path == '/api/hub/transcript/status':
                return self._json(extract_status((qs.get('id') or [''])[0]))
            if path == '/api/hub/radar':
                return self._json(HUB.radar(q, int((qs.get('limit') or ['30'])[0])))
            return self._json({'error': 'not found'}, 404)
        except Exception as e:
            log('[WARN] hub get %s: %s' % (path, str(e)[:200]))
            return self._json({'error': str(e)[:300]}, 500)

    def _hub_post(self, path, req):
        if HUB is None:
            return self._json({'error': 'hub module unavailable'}, 500)
        try:
            if path == '/api/hub/ingest':
                return self._json({'ok': True, 'saved': HUB.save(req or {})})
            if path == '/api/hub/fetch':
                return self._json(HUB.fetch((req or {}).get('url') or ''))
            if path == '/api/hub/delete':
                return self._json(HUB.remove((req or {}).get('id') or ''))
            if path == '/api/hub/analyze':
                return self._json(hub_analyze(req or {}))
            if path == '/api/hub/analyze/start':
                return self._json(analyze_start(req or {}))
            if path == '/api/hub/transcript':
                return self._json(hub_transcript(req or {}))
            if path == '/api/hub/transcript/start':
                return self._json(extract_start(req or {}))
            if path == '/api/hub/transcript/local':
                return self._json(local_start(req or {}))
            if path == '/api/hub/transcript/logged':
                return self._json(logged_transcript(req or {}))
            if path == '/api/hub/transcript/logged/start':
                return self._json(logged_start(req or {}))
            if path == '/api/hub/transcript/chrome/start':
                return self._json(chrome_start(req or {}))
            if path == '/api/hub/transcript/manual/start':
                return self._json(manual_start(req or {}))
            if path == '/api/hub/xhs/borrow':
                return self._json(xhs_borrow())
            if path == '/api/hub/insight':
                return self._json(hub_insight(req or {}))
            return self._json({'error': 'not found'}, 404)
        except Exception as e:
            log('[WARN] hub post %s: %s' % (path, str(e)[:200]))
            return self._json({'error': str(e)[:300]}, 500)

    def do_POST(self):
        path = self.path.split('?', 1)[0]
        if path == '/api/covers/warm':
            try:
                n = int(self.headers.get('Content-Length') or 0)
                req = json.loads(self.rfile.read(n).decode('utf-8', 'replace') or '{}') if n else {}
            except Exception:
                req = {}
            return self._json(covers_warm(req.get('urls') or []))

        if path == '/api/topic/borrow':
            try:
                n = int(self.headers.get('Content-Length') or 0)
                req = json.loads(self.rfile.read(n).decode('utf-8', 'replace') or '{}') if n else {}
            except Exception as e:
                return self._json({'ok': False, 'error': 'bad body: ' + str(e)[:120]}, 400)
            try:
                return self._json({'ok': True, 'data': topic_borrow(req)})
            except Exception as e:
                return self._json({'ok': False, 'error': str(e)[:200]}, 500)

        if path == '/api/topic/borrow/album':
            try:
                n = int(self.headers.get('Content-Length') or 0)
                req = json.loads(self.rfile.read(n).decode('utf-8', 'replace') or '{}') if n else {}
            except Exception as e:
                return self._json({'ok': False, 'error': 'bad body: ' + str(e)[:120]}, 400)
            return self._json(borrow_album_start(req))

        if path == '/api/rewrite/start':
            try:
                n = int(self.headers.get('Content-Length') or 0)
                req = json.loads(self.rfile.read(n).decode('utf-8', 'replace') or '{}') if n else {}
            except Exception as e:
                return self._json({'ok': False, 'error': 'bad body: ' + str(e)[:120]}, 400)
            return self._json(rewrite_start(req))

        if path.startswith('/api/hub/'):
            try:
                n = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(n).decode('utf-8', 'replace') if n else '{}'
                req = json.loads(raw or '{}')
            except Exception as e:
                return self._json({'error': 'bad body: ' + str(e)[:200]}, 400)
            return self._hub_post(path, req)
        if path == '/api/ai/save':
            try:
                n = int(self.headers.get('Content-Length') or 0)
                req = json.loads(self.rfile.read(n).decode('utf-8', 'replace') or '{}') if n else {}
            except Exception as e:
                return self._json({'ok': False, 'error': 'bad body: ' + str(e)[:150]}, 400)
            try:
                if (req.get('mode') or '') == 'builtin':
                    mid = (req.get('modelId') or '').strip()
                    ids = [x.get('id') for x in builtin_models()]
                    if mid not in ids:
                        return self._json({'ok': False, 'error': '模型不在内置列表里：' + mid}, 400)
                    g = CFG.get('gzh') or {}
                    g['modelId'] = mid
                    if req.get('temperature') is not None:
                        g['temperature'] = float(req.get('temperature'))
                    CFG['gzh'] = g
                    with io.open(CFG_PATH, 'w', encoding='utf-8') as fh:
                        json.dump(CFG, fh, ensure_ascii=False, indent=2)
                    a = load_ai()
                    a['enabled'] = False
                    save_ai(a)
                    log('[AI] 切回内置 %s' % mid)
                    return self._json({'ok': True, 'ai': ai_public()})

                a = load_ai()
                if req.get('baseUrl') is not None:
                    a['baseUrl'] = _norm_ai_base(str(req.get('baseUrl')).strip())
                if req.get('apiKey') is not None and str(req.get('apiKey')).strip():
                    a['apiKey'] = str(req.get('apiKey')).strip()
                if req.get('model') is not None:
                    a['model'] = str(req.get('model')).strip()
                if req.get('temperature') is not None:
                    a['temperature'] = float(req.get('temperature'))
                if req.get('maxTokens') is not None:
                    a['maxTokens'] = int(req.get('maxTokens') or 0) or None
                if req.get('size') is not None and str(req.get('size')).strip():
                    a['size'] = str(req.get('size')).strip()
                if req.get('proxy') is not None:
                    a['proxy'] = str(req.get('proxy')).strip()
                if req.get('proxyHosts') is not None:
                    a['proxyHosts'] = str(req.get('proxyHosts')).strip()
                if isinstance(req.get('models'), dict):
                    for k in AI_SECTIONS:
                        if req['models'].get(k) is not None:
                            a['models'][k] = str(req['models'].get(k)).strip()
                if req.get('enabled') is not None:
                    a['enabled'] = bool(req.get('enabled'))
                save_ai(a)
                log('[AI] 保存接口 %s enabled=%s' % (a.get('baseUrl', '')[:50], a.get('enabled')))
                return self._json({'ok': True, 'ai': ai_public()})
            except Exception as e:
                return self._json({'ok': False, 'error': str(e)[:200]}, 500)

        if path in ('/api/ai/detect', '/api/ai/test'):
            try:
                n = int(self.headers.get('Content-Length') or 0)
                req = json.loads(self.rfile.read(n).decode('utf-8', 'replace') or '{}') if n else {}
            except Exception as e:
                return self._json({'ok': False, 'error': 'bad body: ' + str(e)[:150]}, 400)
            a = load_ai()
            cfg = {
                'baseUrl': _norm_ai_base((req.get('baseUrl') or a.get('baseUrl') or '').strip()),
                'apiKey': (str(req.get('apiKey')).strip() if req.get('apiKey') else (a.get('apiKey') or '')),
                'model': (req.get('model') or a.get('model') or '').strip(),
                'size': (req.get('size') or a.get('size') or '1024x1024'),
                'proxy': (str(req.get('proxy')).strip() if req.get('proxy') is not None
                          else (a.get('proxy') or '')),
            }
            out = ai_detect(cfg)
            if not out.get('ok'):
                return self._json(out, 400)
            # 探测结果直接落库：填一次，能力自动记住
            a['baseUrl'] = cfg['baseUrl']
            if cfg.get('apiKey'):
                a['apiKey'] = cfg['apiKey']
            if cfg.get('model'):
                a['model'] = cfg['model']
            if req.get('proxy') is not None:
                a['proxy'] = cfg.get('proxy') or ''
            a['models'] = out['models']
            a['caps'] = out['caps']
            a['lastCheck'] = out['checkedAt']
            # 开关以用户手动设置为准：用户开着就别在自检后偷偷关掉
            if req.get('enabled') is not None:
                a['enabled'] = bool(req.get('enabled'))
            elif not a.get('enabled') and any(out['caps'].values()):
                a['enabled'] = True
            save_ai(a)
            log('[AI] 自检 %s -> %s' % (cfg['baseUrl'][:40], out['caps']))
            # 自检通过：把这次填的模型登记进「内置接口」模型列表（下拉里能直接选）
            added = []
            try:
                if out['caps'].get('text'):
                    pl = [x for x in re.split(r'[,，、;；\s]+', str(cfg.get('model') or '')) if x]
                    ids = []
                    for m in pl + [out['models'].get('text') or '']:
                        if m and m not in ids and guess_kind(m) == 'text':
                            ids.append(m)
                    if ids:
                        added = register_builtin_extra(cfg['baseUrl'], cfg.get('apiKey') or a.get('apiKey') or '',
                                                       ids, proxy=cfg.get('proxy') or '')
                        log('[AI] 登记到内置列表：%s' % ','.join(added))
            except Exception as e:
                log('[AI] 登记内置列表失败：%s' % str(e)[:120])
            out['registered'] = added
            out['ai'] = ai_public()
            return self._json(out)

        if path == '/api/ai/gen/image':
            try:
                n = int(self.headers.get('Content-Length') or 0)
                req = json.loads(self.rfile.read(n).decode('utf-8', 'replace') or '{}') if n else {}
            except Exception as e:
                return self._json({'ok': False, 'error': 'bad body: ' + str(e)[:150]}, 400)
            prompt = (req.get('prompt') or '').strip()
            if not prompt:
                return self._json({'ok': False, 'error': 'prompt 不能为空'}, 400)
            eff = ai_effective('image')
            if not eff:
                return self._json({'ok': False, 'error': '还没探测到可用的生图模型'}, 400)
            a = load_ai()
            out = ai_probe_image({'baseUrl': a.get('baseUrl'), 'model': eff['model'],
                                  'apiKey': eff['apiKey'],
                                  'size': (req.get('size') or eff.get('size') or '1024x1024')},
                                 prompt=prompt)
            if not out.get('ok'):
                return self._json(out, 500)
            return self._json({'ok': True, 'url': out.get('file'), 'ms': out.get('ms')})

        if path == '/out/ai/':
            return self._json({'error': 'not found'}, 404)

        if path == '/api/pub/wechat_multi':
            try:
                n = int(self.headers.get('Content-Length') or 0)
                req = json.loads(self.rfile.read(n).decode('utf-8', 'replace') or '{}') if n else {}
            except Exception as e:
                return self._json({'ok': False, 'error': 'bad body: ' + str(e)[:150]}, 400)
            arts = req.get('articles') or []
            base_dir = ''
            if not arts:
                return self._json({'ok': False, 'error': '没有文章'}, 400)
            # 发布包里的图是相对路径（img/xxx.jpg），换成绝对路径并标 data-local，交给引擎上传
            try:
                pkg = os.path.join(os.path.dirname(BASE), '公众号每日发布包')
                dirs = sorted([d for d in os.listdir(pkg) if re.match(r'^\d{4}-\d{2}-\d{2}$', d)]) if os.path.isdir(pkg) else []
                base_dir = os.path.join(pkg, dirs[-1]) if dirs else ''
                if base_dir:
                    for a in arts:
                        h = a.get('html') or ''
                        def _fix(m):
                            tag = m.group(0)
                            src = m.group(1)
                            if src.startswith(('http://', 'https://', 'data:', '//')):
                                return tag
                            fp = os.path.normpath(os.path.join(base_dir, src.replace('\\', '/')))
                            if not os.path.isfile(fp):
                                return tag
                            if 'data-local' in tag:
                                return tag
                            return tag.replace('<img', '<img data-local="' + fp.replace('"', '&quot;') + '"', 1)
                        h2 = re.sub(r'<img[^>]+src=["\']([^"\']+)["\'][^>]*>', _fix, h)
                        a['html'] = h2
            except Exception as e:
                log('[WARN] 发布包图片解析失败：%s' % str(e)[:120])
            # 2026-12-15：大牛论文写作 HTML 的配图是 base64 内嵌（data:image/...），
            # prep_files 不认，统一落成本地文件再标 data-local，草稿正文图才不会丢
            try:
                _nd = _extract_data_imgs(arts)
                if _nd:
                    log('[PUB] 内嵌图落盘 %d 张' % _nd)
            except Exception as e:
                log('[WARN] 内嵌图落盘失败：%s' % str(e)[:120])
            acc = req.get('accountId') or ''
            if not acc:
                try:
                    with io.open(os.path.join(PUB_DIR, 'data', 'accounts.json'), encoding='utf-8') as f:
                        for a in (json.load(f) or []):
                            if a.get('platform') == 'wechat_mp' and a.get('nickname') == req.get('nickname'):
                                acc = a.get('id')
                                break
                    if not acc:
                        with io.open(os.path.join(PUB_DIR, 'data', 'accounts.json'), encoding='utf-8') as f:
                            for a in (json.load(f) or []):
                                if a.get('platform') == 'wechat_mp':
                                    acc = a.get('id')
                                    break
                except Exception:
                    acc = ''
            if not acc:
                return self._json({'ok': False, 'error': '没有可用的公众号账号'}, 400)
            _r = pub_wechat_multi(acc, arts, base_dir=base_dir,
                                  preview=bool(req.get('preview')),
                                  nickname=req.get('nickname') or '')
            if not req.get('preview'):
                # 记一笔，首页卡片就能显示「09:13 已同步」；失败也记，方便回看原因
                _pub_mark('wechat_multi', _r.get('ok'), len(arts),
                          _r.get('error') or ('appmsgid=%s' % _r.get('appmsgid') if _r.get('appmsgid') else ''))
            return self._json(_r)

        if path == '/api/pub/upload':
            return self._pub_upload()
        if path.startswith('/api/pub/'):
            try:
                n = int(self.headers.get('Content-Length') or 0)
                raw = self.rfile.read(n).decode('utf-8', 'replace') if n else '{}'
                req = json.loads(raw or '{}')
            except Exception as e:
                return self._json({'error': 'bad body: ' + str(e)[:200]}, 400)
            sub = path[len('/api/pub'):]
            # 老记录或其它调用方也可能塞超长标题；推之前统一收口到 64 字，
            # 否则公众号草稿接口会以 ret=64702 整单拒收
            if sub.startswith('/publish'):
                _c = req.get('content')
                if isinstance(_c, dict) and (_c.get('type') or 'article') == 'article':
                    _c['title'] = _mp_fit_title(_c.get('title'))
                # 公众号文章 / 小红书图文改走外部浏览器；其余（视频号、抖音、批量）仍交给引擎
                try:
                    _ext = pub_ext_dispatch(req)
                except Exception as e:
                    log('[EXT] 派发失败：%s' % str(e)[:160])
                    _ext = None
                if _ext is not None:
                    return self._json(_ext, 200 if _ext.get('ok') else 500)
            return self._pub('POST', sub, req)
        if path not in ('/api/create', '/api/script', '/api/cards', '/api/cards/reuse', '/api/gzh/refresh',
                        '/api/cover', '/api/cover/ai'):
            return self._json({'error': 'not found'}, 404)
        try:
            n = int(self.headers.get('Content-Length') or 0)
            raw = self.rfile.read(n).decode('utf-8', 'replace') if n else '{}'
            req = json.loads(raw or '{}')
        except Exception as e:
            return self._json({'error': 'bad body: ' + str(e)[:200]}, 400)
        if path == '/api/cover':
            try:
                return self._json({'ok': True, 'cover': build_cover(req or {})})
            except Exception as e:
                log('[WARN] cover: %s %s' % (type(e).__name__, str(e)[:160]))
                return self._json({'error': str(e)[:200]})
        if path == '/api/cover/ai':
            try:
                return self._json({'ok': True, 'cover': build_ai_cover(req or {})})
            except Exception as e:
                log('[WARN] ai cover: %s %s' % (type(e).__name__, str(e)[:200]))
                return self._json({'error': str(e)[:300]})
        if path == '/api/gzh/refresh':
            try:
                return self._json(refresh_gzh_col((req or {}).get('col') or ''))
            except Exception as e:
                msg = str(e)[:240]
                log('[WARN] gzh refresh %s: %s %s' % ((req or {}).get('col'), type(e).__name__, msg))
                if type(e).__name__ == 'NameError':
                    msg = u'服务端脚本异常：' + msg
                return self._json({'error': msg, 'soft': True})
        if path == '/api/script':
            try:
                return self._json({'script': build_script(req)})
            except Exception as e:
                print('[ERR] script', type(e).__name__, str(e)[:300])
                log('[ERR] script %s: %s' % (type(e).__name__, str(e)[:300]))
                return self._json({'error': type(e).__name__ + ': ' + str(e)[:300]}, 502)
        if path == '/api/cards/reuse':
            try:
                return self._json(cards_reuse(req))
            except Exception as e:
                print('[ERR] cards reuse', type(e).__name__, str(e)[:200])
                return self._json({'ok': False, 'error': str(e)[:200]})
        if path == '/api/cards':
            try:
                res = build_cards(req)
                log('cards ok: %s theme=%s imgs=%d' % (res['id'], res['theme'], res['count']))
                return self._json({'ok': True, 'cards': res})
            except Exception as e:
                print('[ERR] cards', type(e).__name__, str(e)[:300])
                log('[ERR] cards %s: %s' % (type(e).__name__, str(e)[:300]))
                return self._json({'error': type(e).__name__ + ': ' + str(e)[:300]}, 502)
        try:
            art = build_article(req)
            log('create ok: %s (%d chars html)' % (art['title'][:40], len(art['html'])))
            return self._json({'ok': True, 'article': art})
        except Exception as e:
            print('[ERR] create', type(e).__name__, str(e)[:300])
            log('[ERR] create %s: %s' % (type(e).__name__, str(e)[:300]))
            return self._json({'error': type(e).__name__ + ': ' + str(e)[:300]}, 502)


def env_report():
    """启动自检：告诉用户哪些功能现在能用、哪些缺东西。省得一个个点过去才发现点不动。"""
    def mark(ok, ok_txt, bad_txt):
        return ('  ok   ' + ok_txt) if ok else ('  --   ' + bad_txt)

    lines = []
    # 飞书多维表
    ft = str((CFG.get('feishu') or {}).get('baseToken') or '')
    feishu_ok = bool(ft) and not ft.startswith('YOUR_') and os.path.isdir(CLI_DIR or '')
    lines.append(mark(feishu_ok,
                      '飞书多维表已配置（选题灵感可用；借鉴按链接取图，不依赖飞书）',
                      '飞书多维表未配置 → 选题灵感取不到数据（其余功能正常；借鉴按链接取图）'))
    # 套图渲染
    card_ok = any(os.path.isfile(os.path.join(d, 'skills', 'xiaohongshu-carousel',
                                              'scripts', 'generate.py'))
                  for d in (BASE, APP_ROOT))
    lines.append(mark(card_ok,
                      '套图渲染组件已就位（3:4 套图可一键出图）',
                      '套图渲染组件缺失 → 3:4 套图不可用，可改用「复制文案」手动排版'))
    # 发布引擎
    pub_ok = False
    try:
        import socket as _sk
        _s = _sk.create_connection(('127.0.0.1', PUB_PORT), timeout=0.6)
        _s.close()
        pub_ok = True
    except Exception:
        pub_ok = False
    _pub_rel = PUB_DIR.replace(BASE, '.').replace('\\', '/') if PUB_DIR else '(未找到)'
    lines.append(mark(pub_ok,
                      '发布引擎在线（%s，端口 %d）' % (_pub_rel, PUB_PORT),
                      '发布引擎未启动（%s，端口 %d）→ 首次发布会自动拉起；'
                      '失败则在该目录执行 node server.js' % (_pub_rel, PUB_PORT)))

    print('')
    print('-' * 62)
    print('  环境自检')
    for x in lines:
        print(x)
    print('-' * 62)
    print('  打开浏览器访问：http://127.0.0.1:%d/' % PORT)
    print('  按 Ctrl+C 停止')
    print('')
    try:
        import sys as _sys
        _sys.stdout.flush()
    except Exception:
        pass
    log('[startup] feishu=%s cards=%s pub=%s' % (feishu_ok, card_ok, pub_ok))


def _port_busy(port):
    """True when something already listens on the port.

    HTTPServer sets allow_reuse_address=1, and on Windows SO_REUSEADDR lets a second
    process bind the SAME port -- two builds then split incoming requests, so half the
    calls hit stale code (this is what made /api/cover fail intermittently with rc=5
    while the identical command worked from a fresh instance). Probe before binding.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        return s.connect_ex(('127.0.0.1', port)) == 0
    finally:
        s.close()


def main():
    log('starting: port=%d cli_dir=%s node_dir=%s' % (PORT, CLI_DIR, NODE_DIR))
    # HTTPServer sets allow_reuse_address=1 and Windows then lets TWO processes bind
    # the same port and split requests (half of them hit stale code). Probe first.
    if _port_busy(PORT):
        print('')
        print('  端口 %d 上已经有一个实例在跑，这个窗口直接退出。' % PORT)
        print('  要用它请打开 http://127.0.0.1:%d/' % PORT)
        print('')
        log('port %d already served by another instance, exit' % PORT)
        return
    try:
        srv = ThreadingHTTPServer(('127.0.0.1', PORT), H)
    except OSError as e:
        print('')
        print('  [启动失败] 端口 %d 已被占用：%s' % (PORT, e))
        print('  可能已经有一个实例在跑了 —— 直接浏览器打开 http://127.0.0.1:%d/ 看看。' % PORT)
        print('  要换端口：编辑 config.json 里的 "port"，改成 8766 之类的再启动。')
        print('')
        log('port in use, exit: %s' % e)
        return
    log('listening on 127.0.0.1:%d' % PORT)
    env_report()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        log('stopped by KeyboardInterrupt')


if __name__ == '__main__':
    main()
