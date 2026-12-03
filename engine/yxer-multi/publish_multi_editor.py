# -*- coding: utf-8 -*-
"""把多篇文章写进公众号草稿箱（多图文），正文用"真实粘贴"保住排版。

用法:
  python publish_multi_editor.py --account <accountId> --json <articles.json> [--keep-open]
输入 json: {"articles":[{"title":"...","html":"...","digest":"..."}]}
输出: 最后一行 JSON {"ok":true,"count":N,"saved":true} 或 {"ok":false,"error":"..."}
"""
import argparse
import base64
import io
import json
import os
import re
import sys
import time

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'
PROFILES = os.path.join(HERE, 'profiles')


def log(msg):
    print('[pub] ' + str(msg), flush=True)


def cookie_str(ctx):
    return '; '.join('%s=%s' % (c['name'], c['value']) for c in ctx.cookies())


def upload_img(ctx, token, fp):
    """本地图上传到微信 CDN（用 Playwright 的 request 上下文，自带登录 cookie）"""
    try:
        with open(fp, 'rb') as f:
            r = ctx.request.post(
                'https://mp.weixin.qq.com/cgi-bin/media/uploadimg?action=uploadimg&token=%s&lang=zh_CN' % token,
                multipart={'media': {'name': os.path.basename(fp), 'mimeType': 'image/png', 'buffer': f.read()}},
                headers={'Referer': 'https://mp.weixin.qq.com/'},
                timeout=60000)
        j = r.json()
        return j.get('url') or ''
    except Exception as e:
        log('上传失败 %s: %s' % (os.path.basename(fp), str(e)[:80]))
        return ''


MIME = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
        '.gif': 'image/gif', '.webp': 'image/webp', '.bmp': 'image/bmp'}


def to_data_uri(fp):
    try:
        ext = os.path.splitext(fp)[1].lower()
        mime = MIME.get(ext, 'image/png')
        with open(fp, 'rb') as f:
            b64 = base64.b64encode(f.read()).decode()
        return 'data:%s;base64,%s' % (mime, b64)
    except Exception as e:
        log('读图失败 %s: %s' % (os.path.basename(fp), str(e)[:60]))
        return ''


def prep_html(ctx, token, html, base_dir=''):
    """本地图转 base64 内嵌（微信粘贴时会自动转存到自己 CDN），并清掉微信不认的属性"""
    def repl(m):
        tag = m.group(0)
        lm = re.search(r'data-local=["\']([^"\']+)["\']', tag, re.I)
        src_m = re.search(r'src=["\']([^"\']+)["\']', tag, re.I)
        fp = ''
        if lm:
            fp = lm.group(1).replace('&quot;', '"')
        elif src_m and base_dir:
            src = src_m.group(1)
            if not src.startswith(('http://', 'https://', 'data:')):
                fp = os.path.normpath(os.path.join(base_dir, src.replace('\\', '/')))
        if fp and os.path.isfile(fp):
            uri = to_data_uri(fp)
            if uri:
                tag = re.sub(r'src=["\'][^"\']*["\']', 'src="%s"' % uri, tag, count=1)
        tag = re.sub(r'\sdata-local=["\'][^"\']*["\']', '', tag)
        tag = re.sub(r'\sdata-src=["\'][^"\']*["\']', '', tag)
        tag = re.sub(r'\s(center-img|data-wxdrop)(=["\'][^"\']*["\'])?', '', tag)
        tag = re.sub(r'\s*(position|opacity|transform|z-index|box-shadow|filter)\s*:[^;"]*;?', '', tag)
        tag = re.sub(r'style="\s*;?\s*"', '', tag)
        return tag
    html = re.sub(r'<img\b[^>]*>', repl, html, flags=re.I)
    html = re.sub(r'<div\b', '<section', html, flags=re.I)
    html = re.sub(r'</div>', '</section>', html, flags=re.I)
    return html


def click_text(page, text, nth=0):
    loc = page.get_by_text(text, exact=False)
    n = loc.count()
    if n <= nth:
        return False
    try:
        loc.nth(nth).click(timeout=5000)
        return True
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--account', required=True)
    ap.add_argument('--json', required=True)
    ap.add_argument('--base-dir', default='')
    ap.add_argument('--keep-open', action='store_true')
    ap.add_argument('--show', action='store_true', help='显示窗口（默认后台无头，不打扰用户）')
    a = ap.parse_args()

    with io.open(a.json, encoding='utf-8') as f:
        spec = json.load(f)
    arts = spec.get('articles') or []
    if not arts:
        print(json.dumps({'ok': False, 'error': '没有文章'}))
        return

    profile = os.path.join(PROFILES, a.account)
    if not os.path.isdir(profile):
        print(json.dumps({'ok': False, 'error': 'profile 不存在: ' + profile}))
        return

    with sync_playwright() as pw:
        # 默认：窗口放到屏幕外（不是无头），微信编辑器的「新建内容」只在有窗口时可用；
        # 放屏外既不挡视线也不抢焦点，用户感觉不到
        offscreen = not a.show
        args = ['--no-first-run', '--no-default-browser-check', '--window-size=1440,900']
        if offscreen:
            args += ['--window-position=-3200,-3200']
        ctx = pw.chromium.launch_persistent_context(
            profile, executable_path=CHROME, headless=False, args=args)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto('https://mp.weixin.qq.com/', wait_until='domcontentloaded', timeout=60000)
            page.wait_for_timeout(3000)
            token = ''
            for _ in range(20):
                m = re.search(r'token=(\d+)', page.url)
                if m:
                    token = m.group(1)
                    break
                page.wait_for_timeout(500)
            if not token:
                print(json.dumps({'ok': False, 'error': '没拿到 token（可能登录失效）'}))
                return
            log('token=%s 篇数=%d' % (token, len(arts)))

            url = ('https://mp.weixin.qq.com/cgi-bin/appmsg?t=media/appmsg_edit_v2&action=edit&isNew=1'
                   '&type=77&token=%s&lang=zh_CN' % token)
            page.goto(url, wait_until='domcontentloaded', timeout=60000)
            page.wait_for_timeout(6000)

            for i, art in enumerate(arts):
                title = (art.get('title') or '').strip()
                html = prep_html(ctx, token, art.get('html') or '', a.base_dir)
                log('第%d篇 标题=%s 字数=%d' % (i + 1, title[:24], len(html)))

                if i > 0:
                    # 新增一篇：优先点 class=create_access_primary（「＋ 新建内容」整块）
                    clicked = False
                    try:
                        loc = page.locator('.create_access_primary')
                        if loc.count() > 0:
                            loc.first.click(force=True, timeout=6000)
                            clicked = True
                    except Exception as e:
                        log('点击新建块失败: ' + str(e)[:60])
                    if not clicked:
                        try:
                            pt = page.evaluate("""() => {
                              const e = document.querySelector('.create_access_primary')
                                || [...document.querySelectorAll('div,span')].find(x => /新建内容/.test(x.textContent||''));
                              if (!e) return '';
                              const r = e.getBoundingClientRect();
                              return JSON.stringify({x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2)});
                            }""")
                            if pt:
                                q = json.loads(pt)
                                page.mouse.click(q['x'], q['y'])
                                clicked = True
                        except Exception:
                            pass
                    page.wait_for_timeout(2000)
                    for _ in range(10):
                        tv = page.evaluate("() => { const t=document.querySelector('#title'); return t?t.value:'' }")
                        if not (tv or '').strip():
                            break
                        page.wait_for_timeout(500)
                    tv2 = page.evaluate("() => { const t=document.querySelector('#title'); return t?t.value:'' }") or ''
                    log('  新篇标题="%s" 点击=%s' % (tv2[:14], clicked))
                    if tv2.strip():
                        log('  ⚠ 新增一篇没成功，第二篇会覆盖第一篇')

                # 标题
                try:
                    page.fill('#title', title, timeout=8000)
                except Exception:
                    page.evaluate("""(t) => {
                      const el = document.querySelector('#title');
                      if (el) { el.value = t; el.dispatchEvent(new Event('input', {bubbles:true})); }
                    }""", title)

                # 正文：点最大编辑器 → 粘贴
                eds = page.query_selector_all('.ProseMirror')
                best, area = None, 0
                for e in eds:
                    b = e.bounding_box()
                    if b and b['width'] * b['height'] > area:
                        area = b['width'] * b['height']
                        best = e
                if not best:
                    print(json.dumps({'ok': False, 'error': '找不到正文编辑器'}))
                    return
                best.click()
                page.wait_for_timeout(400)
                # 页面内投递 paste（不占用系统剪贴板，不影响用户正在复制粘贴）
                page.evaluate("""(h) => {
                  const ed = [...document.querySelectorAll('.ProseMirror')]
                    .sort((a,b)=>b.getBoundingClientRect().width*b.getBoundingClientRect().height
                                -a.getBoundingClientRect().width*a.getBoundingClientRect().height)[0];
                  if (!ed) return;
                  ed.focus();
                  const dt = new DataTransfer();
                  dt.setData('text/html', h);
                  dt.setData('text/plain', '');
                  const ev = new ClipboardEvent('paste', { bubbles: true, cancelable: true });
                  Object.defineProperty(ev, 'clipboardData', { value: dt });
                  ed.dispatchEvent(ev);
                }""", '<meta charset="utf-8">' + html)
                page.wait_for_timeout(6000)
                st = page.evaluate("""() => {
                  const ed = [...document.querySelectorAll('.ProseMirror')]
                    .sort((a,b)=>b.getBoundingClientRect().width*b.getBoundingClientRect().height
                                -a.getBoundingClientRect().width*a.getBoundingClientRect().height)[0];
                  if (!ed) return {imgs:0, text:0};
                  return {imgs: ed.querySelectorAll('img').length, text: (ed.innerText||'').length};
                }""")
                log('  粘贴后：图片 %s 张，文字 %s 字' % (st.get('imgs'), st.get('text')))

            # 保存草稿
            saved = False
            for txt in ('保存为草稿', '保存'):
                if click_text(page, txt):
                    saved = True
                    break
            page.wait_for_timeout(3000)
            log('保存=%s' % saved)
            page.screenshot(path=os.path.join(HERE, 'data', 'pub_multi_editor.png'))
            print(json.dumps({'ok': True, 'count': len(arts), 'saved': saved, 'token': token}))
        except Exception as e:
            print(json.dumps({'ok': False, 'error': str(e)[:200]}))
        finally:
            if not a.keep_open:
                try:
                    ctx.close()
                except Exception:
                    pass


if __name__ == '__main__':
    main()
