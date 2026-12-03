# -*- coding: utf-8 -*-
"""把已存在的多图文草稿逐篇替换成富文本（保住排版、配色、图片）。

用法:
  python replace_draft_bodies.py --account <id> --appmsgid <id> --json <articles.json> [--base-dir <发布包目录>]
输出最后一行: {"ok":true,"count":N,"saved":true}

原理：先用接口建好 N 篇骨架（标题/顺序/图片都有），再打开草稿编辑页，
逐篇点左侧卡片 → 清空正文 → 页面内投递 paste（富文本），最后保存。
不新增篇，所以不依赖「新建内容」按钮；不写系统剪贴板，不影响用户。
"""
import argparse
import base64
import json
import os
import re
import sys
import time

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'
PROFILES = os.path.join(HERE, 'profiles')
MIME = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
        '.gif': 'image/gif', '.webp': 'image/webp', '.bmp': 'image/bmp'}


def log(m):
    print('[replace] ' + str(m), flush=True)


def to_data_uri(fp):
    try:
        mime = MIME.get(os.path.splitext(fp)[1].lower(), 'image/png')
        with open(fp, 'rb') as f:
            return 'data:%s;base64,%s' % (mime, base64.b64encode(f.read()).decode())
    except Exception as e:
        log('读图失败 %s: %s' % (os.path.basename(fp), str(e)[:50]))
        return ''


def prep(html, base_dir):
    def repl(m):
        tag = m.group(0)
        lm = re.search(r'data-local=["\']([^"\']+)["\']', tag, re.I)
        sm = re.search(r'src=["\']([^"\']+)["\']', tag, re.I)
        fp = ''
        if lm:
            fp = lm.group(1).replace('&quot;', '"')
        elif sm and base_dir:
            src = sm.group(1)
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


def body_ed(page):
    return page.evaluate("""() => {
      const list = [...document.querySelectorAll('.ProseMirror')]
        .filter(e => e.getBoundingClientRect().height > 60)
        .sort((a,b) => b.getBoundingClientRect().height - a.getBoundingClientRect().height);
      const ed = list[0];
      if (!ed) return null;
      ed.focus();
      return { text: (ed.innerText||'').replace(/\\s+/g,' ').slice(0,30),
               color: /color/.test(ed.innerHTML) };
    }""")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--account', required=True)
    ap.add_argument('--appmsgid', required=True)
    ap.add_argument('--json', required=True)
    ap.add_argument('--base-dir', default='')
    a = ap.parse_args()

    with open(a.json, encoding='utf-8') as f:
        arts = (json.load(f) or {}).get('articles') or []
    if not arts:
        print(json.dumps({'ok': False, 'error': '没有文章'}))
        return

    profile = os.path.join(PROFILES, a.account)
    if not os.path.isdir(profile):
        print(json.dumps({'ok': False, 'error': 'profile 不存在'}))
        return

    with sync_playwright() as pw:
        # 离屏窗口：不遮挡、不置顶（用户规则）
        # profile 可能刚被发布引擎占用，等它释放后重试
        ctx = None
        for attempt in range(4):
            try:
                ctx = pw.chromium.launch_persistent_context(
                    profile, executable_path=CHROME, headless=False,
                    args=['--no-first-run', '--no-default-browser-check',
                          '--window-size=1440,900', '--window-position=-3200,-3200'])
                break
            except Exception as e:
                log('浏览器被占用，第%d次重试（%s）' % (attempt + 1, str(e)[:50]))
                time.sleep(8)
        if ctx is None:
            print(json.dumps({'ok': False, 'error': '浏览器 profile 一直被占用'}))
            return
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto('https://mp.weixin.qq.com/', wait_until='domcontentloaded', timeout=60000)
            page.wait_for_timeout(3000)
            m = re.search(r'token=(\d+)', page.url)
            if not m:
                print(json.dumps({'ok': False, 'error': '登录失效'}))
                return
            token = m.group(1)
            page.goto('https://mp.weixin.qq.com/cgi-bin/appmsg?t=media/appmsg_edit&action=edit&type=77'
                      '&appmsgid=%s&token=%s&lang=zh_CN' % (a.appmsgid, token),
                      wait_until='domcontentloaded', timeout=60000)
            page.wait_for_timeout(8000)
            items = page.query_selector_all('.appmsg_item')
            log('草稿篇数=%d 待替换=%d' % (len(items), len(arts)))
            if not items:
                print(json.dumps({'ok': False, 'error': '草稿里没有图文（可能已删除）'}))
                return

            done = 0
            for i, art in enumerate(arts):
                if i >= len(items):
                    break
                html = prep(art.get('html') or '', a.base_dir)
                items[i].click()
                page.wait_for_timeout(2200)
                page.evaluate("""() => {
                  const ed = [...document.querySelectorAll('.ProseMirror')]
                    .filter(e => e.getBoundingClientRect().height > 60)
                    .sort((a,b)=>b.getBoundingClientRect().height-a.getBoundingClientRect().height)[0];
                  if (ed) ed.focus();
                }""")
                page.wait_for_timeout(300)
                page.keyboard.press('Control+A')
                page.wait_for_timeout(200)
                page.keyboard.press('Delete')
                page.wait_for_timeout(400)
                page.evaluate("""(h) => {
                  const ed = [...document.querySelectorAll('.ProseMirror')]
                    .filter(e => e.getBoundingClientRect().height > 60)
                    .sort((a,b)=>b.getBoundingClientRect().height-a.getBoundingClientRect().height)[0];
                  if (!ed) return;
                  ed.focus();
                  const dt = new DataTransfer();
                  dt.setData('text/html', h);
                  dt.setData('text/plain', '');
                  const ev = new ClipboardEvent('paste', { bubbles: true, cancelable: true });
                  Object.defineProperty(ev, 'clipboardData', { value: dt });
                  ed.dispatchEvent(ev);
                }""", '<meta charset="utf-8">' + html)
                page.wait_for_timeout(3500)
                st = body_ed(page) or {}
                ok = bool(st.get('color'))
                if ok:
                    done += 1
                log('第%d篇 %s 字数=%s' % (i + 1, 'OK' if ok else '样式未生效', len(html)))

            saved = False
            try:
                page.get_by_text('保存为草稿', exact=False).first.click(timeout=8000)
                saved = True
            except Exception as e:
                log('保存点击失败: ' + str(e)[:60])
            page.wait_for_timeout(2500)
            log('保存=%s 成功替换=%d/%d' % (saved, done, min(len(arts), len(items))))
            print(json.dumps({'ok': done > 0, 'count': done, 'saved': saved, 'appmsgid': a.appmsgid}))
        except Exception as e:
            print(json.dumps({'ok': False, 'error': str(e)[:180]}))
        finally:
            try:
                ctx.close()
            except Exception:
                pass


if __name__ == '__main__':
    main()
