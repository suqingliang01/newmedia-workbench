#!/usr/bin/env python3
"""Browser-based fetch for JS-heavy platforms. Outputs ASCII JSON to stdout."""
import argparse, json, os, sys, time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROFILE_ROOT = os.path.join(BASE, 'data', 'profiles')
XHS_PROFILE = os.path.join(os.path.expanduser('~'), '.workbuddy', 'skills',
                           'xhs-keyword-collector', 'xhs_profile')


def profile_for(platform):
    if platform == 'xhs' and os.path.isdir(XHS_PROFILE):
        return XHS_PROFILE
    name = {'xhs': 'xhs', 'douyin': 'douyin', 'channels': 'channels'}.get(platform, 'generic')
    p = os.path.join(PROFILE_ROOT, name)
    if not os.path.isdir(p):
        os.makedirs(p)
    return p


def pick(page, sels, timeout=15000):
    for s in sels:
        try:
            page.wait_for_selector(s, timeout=timeout, state='attached')
            el = page.query_selector(s)
            if el:
                v = (el.inner_text() or '').strip()
                if v:
                    return v
        except Exception:
            pass
    return ''


def media_urls(page, platform):
    js = """() => {
      var out = [];
      function add(u){ u = (u||'').trim(); if(u && u.indexOf('data:') !== 0 && out.indexOf(u) < 0 && out.length < 20) out.push(u); }
      var sels = %s;
      sels.forEach(function(s){
        document.querySelectorAll(s).forEach(function(el){
          if(el.tagName === 'VIDEO'){ add(el.src || el.currentSrc || ''); }
          else { add(el.src || el.getAttribute('data-src') || ''); }
        });
      });
      if(%s){
        document.querySelectorAll('img').forEach(function(im){
          var u = im.src || im.getAttribute('data-src') || '';
          var par = im.parentElement, bad = false, depth = 0;
          while(par && depth < 5){
            var c = String(par.className || '');
            if(c.indexOf('feeds-container') >= 0 || c.indexOf('note-item') >= 0){ bad = true; break; }
            par = par.parentElement; depth++;
          }
          if(!bad && (u.indexOf('xhscdn') >= 0 || u.indexOf('xhslink') >= 0)
             && (im.naturalWidth >= 300 || im.width >= 300)) add(u);
        });
      }
      return out;
    }"""
    sels = {
        'xhs': "['#detail-image-container img','.note-slider-img','.swiper-slide img','.media-container img','.image-container img']",
        'douyin': "['video','video source']",
        'channels': "['video','video source']",
    }.get(platform, "['video','video source','img']")
    try:
        return page.evaluate(js % (sels, 'true' if platform == 'xhs' else 'false')) or []
    except Exception:
        return []


def extract(page, platform):
    if platform == 'xhs':
        title = pick(page, ['#detail-title', '.note-title', 'h1'], 20000)
        desc = pick(page, ['#detail-desc', '.note-text', '.desc'], 8000)
        author = pick(page, ['.author .name', '.username', '.user-name'], 4000)
        body = '\n'.join(x for x in (title, author, desc) if x)
        return title or page.title(), body
    if platform == 'douyin':
        title = pick(page, ['h1', '[data-e2e="video-desc"]', '.video-desc'], 20000)
        meta = page.evaluate("""() => {
          var m = document.querySelector('meta[name="description"]');
          return m ? (m.content||'') : '';
        }""")
        body = page.evaluate("""() => {
          var t = document.body.innerText || '';
          var i = t.indexOf('全部评论');
          return (i > 0 ? t.slice(0, i) : t.slice(0, 1800));
        }""")
        lines = [x.strip() for x in body.split('\n') if x.strip()]
        keep = []
        for ln in lines:
            if ln in ('登录', '投稿', '消息', '通知', '客户端', '充钻石', '举报', '读屏标签'):
                continue
            if ln.startswith('00:00') or ln.startswith('发布时间：'):
                continue
            keep.append(ln)
        text = '\n'.join(keep[:60])
        if title:
            text = title + '\n' + text
        elif meta:
            text = meta + '\n' + text
        return title or page.title(), text
    if platform == 'channels':
        body = page.evaluate("""() => (document.body.innerText||'').slice(0, 2500)""")
        lines = [x.strip() for x in body.split('\n') if x.strip()]
        skip = ('视频号', '可扫码前往微信观看此内容', '石家庄市')
        lines = [x for x in lines if x not in skip]
        text = '\n'.join(lines[:40])
        return lines[0] if lines else page.title(), text
    title = page.title()
    body = page.evaluate("""() => (document.body.innerText||'').slice(0, 60000)""")
    return title, body


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--url', required=True)
    ap.add_argument('--platform', default='web')
    ap.add_argument('--wait', type=int, default=8000)
    a = ap.parse_args()
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        print(json.dumps({'ok': False, 'error': 'playwright unavailable: ' + str(e)[:120]}))
        return 0
    profile = profile_for(a.platform)
    out = {'ok': False, 'platform': a.platform, 'url': a.url, 'profile': profile}
    net_media = []
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                profile, headless=True, locale='zh-CN',
                args=['--disable-blink-features=AutomationControlled'])
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            if a.platform in ('xhs', 'douyin', 'channels'):
                def watch(req):
                    u = req.url.lower()
                    if u.startswith('blob:'):
                        return
                    if any(x in u for x in ('.css', '.js', '.gif', 'aweme/v1/web/',
                                            'avatar', 'imageview2')):
                        return
                    hit = any(x in u for x in (
                        'douyinvod.com', 'sns-video', 'finder.video.qq.com',
                        'stodownload', 'mime_type=video_mp4', '/video/tos/'))
                    if hit and req.url not in net_media:
                        net_media.append(req.url)
                page.on('request', watch)
            page.goto(a.url, wait_until='domcontentloaded', timeout=60000)
            page.wait_for_timeout(a.wait)
            title, text = extract(page, a.platform)
            found = media_urls(page, a.platform)
            images, videos = [], []
            if a.platform == 'xhs':
                images = found
                videos = net_media[:]
            else:
                videos = found
                for u in net_media[:20]:
                    if u not in videos:
                        videos.append(u)
            out = {'ok': bool(text and len(text) > 15), 'platform': a.platform,
                   'url': a.url, 'title': title or '', 'text': text or '',
                   'chars': len(text or ''), 'images': images[:20],
                   'media': videos[:20]}
            ctx.close()
    except Exception as e:
        out['error'] = str(e)[:300]
    print(json.dumps(out, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    main()
