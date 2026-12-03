# -*- coding: utf-8 -*-
"""公众号多图文一步到位：一个浏览器进程内完成「建 N 篇骨架 → 逐篇套富文本 → 保存草稿」。

用法:
  python publish_all_in_one.py --account <id> --json <articles.json> [--base-dir <dir>] [--preview]
输出最后一行: {"ok":true,"appmsgid":"...","count":N,"saved":true}

特点：
- 不经过发布引擎，不会和它抢 Chrome profile
- 不写系统剪贴板（页面内投递 paste），不影响用户复制粘贴
- 窗口离屏，不置顶、不抢焦点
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

# 公众号图文提交表单的固定字段（与网页编辑器一致）
FIELDS = {
    'applyori': '0', 'ad_video_transition': '', 'can_reward': '0', 'pay_gifts_count': '0',
    'reward_reply_id': '', 'related_video': '', 'is_video_recommend': '-1',
    'allow_fast_reprint': '0', 'writerid': '0', 'fileid': '0', 'auto_gen_digest': '1',
    'need_open_comment': '0', 'only_fans_can_comment': '0', 'only_fans_days_can_comment': '0',
    'reply_flag': '0', 'claim_source_type': '0', 'crop_list': '{}', 'music_id': '',
    'video_id': '', 'voteid': '', 'voteismlt': '', 'supervoteid': '', 'cardid': '',
    'cardquantity': '', 'cardlimit': '', 'vid_type': '', 'show_cover_pic': '0',
    'shortvideofileid': '', 'copyright_type': '1', 'is_cartoon_copyright': '0',
    'copyright_img_list': '0', 'releasefirst': '', 'platform': '', 'reprint_permit_type': '',
    'allow_reprint': '', 'allow_reprint_modify': '', 'original_article_type': '',
    'ori_white_list': '', 'video_ori_status': '', 'hit_nickname': '', 'free_content': '',
    'fee': '0', 'ad_id': '', 'guide_words': '', 'is_share_copyright': '0',
    'share_copyright_url': '', 'source_article_type': '', 'reprint_recommend_title': '',
    'reprint_recommend_content': '', 'share_page_type': '0',
    'share_imageinfo': '{"list":[]}', 'share_video_id': '', 'dot': '{}',
    'share_voice_id': '', 'insert_ad_mode': '', 'categories_list': '[]',
    'is_pay_subscribe': '0', 'pay_fee': '', 'pay_preview_percent': '', 'pay_desc': '',
    'appmsg_album_info': '{"appmsg_album_infos":[]}', 'can_insert_ad': '1',
    'audio_info': '{"audio_infos":[]}', 'danmu_pub_type': '0', 'compose_info': '',
    'cdn_url': '', 'cdn_1_1_url': '', 'cdn_url_back': '',
}


def log(m):
    print('[publish] ' + str(m), flush=True)


def to_data_uri(fp):
    try:
        mime = MIME.get(os.path.splitext(fp)[1].lower(), 'image/png')
        with open(fp, 'rb') as f:
            return 'data:%s;base64,%s' % (mime, base64.b64encode(f.read()).decode())
    except Exception as e:
        log('读图失败 %s: %s' % (os.path.basename(fp), str(e)[:50]))
        return ''


def prep(html, base_dir):
    """把 <img> 的本地路径统一标到 data-local，src 保持原样。

    真正的图片上传放到编辑器页面里做（微信素材接口），base64 一律不往正文塞：
    实测 base64 图保存草稿后会被微信丢弃，正文只剩空位。
    """
    def repl(m):
        tag = m.group(0)
        lm = re.search(r'data-local=["\']([^"\']+)["\']', tag, re.I)
        sm = re.search(r'src=["\']([^"\']+)["\']', tag, re.I)
        fp = ''
        if lm:
            fp = lm.group(1).replace('&quot;', '"')
        elif sm and base_dir:
            src = sm.group(1)
            if not src.startswith(('http://', 'https://', 'data:', '//')):
                fp = os.path.normpath(os.path.join(base_dir, src.replace('\\', '/')))
        if fp and os.path.isfile(fp):
            if not lm:
                tag = tag.replace('<img', '<img data-local="%s"' % fp.replace('"', '&quot;'), 1)
        else:
            # 找不到本地文件：去掉 data-local，交给微信尽量按原 src 处理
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


UPLOAD_JS = """async ({ b64, name, token }) => {
  try {
    const bin = atob(b64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    const fd = new FormData();
    fd.append('file', new Blob([arr], { type: 'image/jpeg' }), name);
    const url = '/cgi-bin/filetransfer?action=upload_material&f=json&ajax=1&scene=8'
      + '&writetype=doublewrite&fileid=&uploadfile=&token=' + token;
    const res = await fetch(url, { method: 'POST', body: fd, credentials: 'include' });
    const txt = await res.text();
    try {
      const j = JSON.parse(txt);
      return j.cdn_url || j.url || '';
    } catch (e) {
      return 'ERR ' + txt.slice(0, 120);
    }
  } catch (e) {
    return 'ERR ' + String(e.message || e);
  }
}"""


def upload_local(page, token, fp, cache, log=print):
    """把本地图片传到微信素材库，返回 CDN 地址（同一张只传一次）。"""
    if fp in cache:
        return cache[fp]
    url = ''
    try:
        if not os.path.isfile(fp):
            log('  图片不存在：%s' % fp)
        else:
            b64 = base64.b64encode(open(fp, 'rb').read()).decode()
            name = os.path.basename(fp) or 'fig.jpg'
            r = page.evaluate(UPLOAD_JS, {'b64': b64, 'name': name, 'token': token})
            if r and not str(r).startswith('ERR'):
                url = str(r)
            else:
                log('  上传失败 %s -> %s' % (os.path.basename(fp), str(r)[:90]))
    except Exception as e:
        log('  上传异常 %s: %s' % (os.path.basename(fp), str(e)[:80]))
    cache[fp] = url
    return url


def swap_imgs(page, token, html, cache, log=print):
    """把 data-local 的图片换成微信 CDN 地址。"""
    def repl(m):
        tag = m.group(0)
        lm = re.search(r'data-local=["\']([^"\']+)["\']', tag, re.I)
        if not lm:
            return tag
        fp = lm.group(1).replace('&quot;', '"')
        url = upload_local(page, token, fp, cache, log)
        if not url:
            return tag
        tag = re.sub(r'src=["\'][^"\']*["\']', 'src="%s"' % url, tag, count=1)
        tag = re.sub(r'\sdata-local=["\'][^"\']*["\']', '', tag)
        return tag
    return re.sub(r'<img\b[^>]*>', repl, html, flags=re.I)


def build_form(arts, token):
    """拼多图文提交表单：公共参数一次，每篇只带自己的字段"""
    n = len(arts)
    head = ['token=%s' % token, 'lang=zh_CN', 'f=json', 'ajax=1',
            'random=0.%d' % int(time.time() * 1000), 'AppMsgId=',
            'count=%d' % n, 'articlenum=%d' % n, 'data_seq=0',
            'operate_from=Chrome', 'isnew=0', 'remind_flag=null']
    parts = list(head)
    for i, a in enumerate(arts):
        kv = dict(FIELDS)
        kv['title'] = a.get('title') or ''
        kv['author'] = a.get('author') or ''
        kv['digest'] = a.get('digest') or ''
        kv['content'] = a.get('html') or '<p></p>'
        kv['sourceurl'] = a.get('sourceUrl') or ''
        for k, v in kv.items():
            parts.append('%s%d=%s' % (k, i, quote(str(v))))
    return '&'.join(parts)


def quote(s):
    from urllib.parse import quote as q
    return q(s, safe='')


def run(a):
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
        ctx = None
        for i in range(3):
            try:
                ctx = pw.chromium.launch_persistent_context(
                    profile, executable_path=CHROME, headless=False,
                    args=['--no-first-run', '--no-default-browser-check',
                          '--window-size=1440,900', '--window-position=-3200,-3200'])
                break
            except Exception as e:
                log('浏览器被占用，重试 %d（%s）' % (i + 1, str(e)[:40]))
                time.sleep(8)
        if ctx is None:
            print(json.dumps({'ok': False, 'error': 'profile 被占用'}))
            return
        # original flag from CLI; empty means decide by account later
        orig = getattr(a, 'original', '') or ''
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        try:
            page.goto('https://mp.weixin.qq.com/', wait_until='domcontentloaded', timeout=60000)
            page.wait_for_timeout(3000)
            m = re.search(r'token=(\d+)', page.url)
            if not m:
                print(json.dumps({'ok': False, 'error': '登录失效，请在工具里重新扫码'}))
                return
            token = m.group(1)
            page.goto('https://mp.weixin.qq.com/cgi-bin/appmsg?t=media/appmsg_edit_v2&action=edit&isNew=1'
                      '&type=77&token=%s&lang=zh_CN' % token, wait_until='domcontentloaded', timeout=60000)
            page.wait_for_timeout(6000)

            # 1) 页面内提交 N 篇骨架
            slim = [{'title': (x.get('title') or '')[:64], 'html': '<p></p>'} for x in arts]
            form = build_form(slim, token)
            log('提交骨架 %d 篇' % len(arts))
            res = page.evaluate("""async (form) => {
              const r = await fetch('/cgi-bin/operate_appmsg?t=ajax-response&sub=create&type=77&token='
                + new URLSearchParams(form).get('token') + '&lang=zh_CN', {
                method: 'POST',
                headers: {'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
                          'X-Requested-With': 'XMLHttpRequest'},
                credentials: 'include', body: form
              });
              return await r.text();
            }""", form)
            j = {}
            try:
                j = json.loads(res)
            except Exception:
                pass
            appid = str((j or {}).get('appMsgId') or (j or {}).get('appmsgid') or '')
            ret = ((j or {}).get('base_resp') or {}).get('ret')
            log('骨架返回 ret=%s appMsgId=%s' % (ret, appid))
            if ret not in (0, '0') or not appid:
                print(json.dumps({'ok': False, 'error': '建骨架失败：' + str(res)[:150]}))
                return
            if a.preview:
                print(json.dumps({'ok': True, 'appmsgid': appid, 'count': 0, 'stage': 'skeleton'}))
                return

            # 2) 打开草稿编辑页，逐篇套富文本
            page.goto('https://mp.weixin.qq.com/cgi-bin/appmsg?t=media/appmsg_edit&action=edit&type=77'
                      '&appmsgid=%s&token=%s&lang=zh_CN' % (appid, token),
                      wait_until='domcontentloaded', timeout=60000)
            page.wait_for_timeout(8000)
            items = page.query_selector_all('.appmsg_item')
            log('编辑页篇数=%d' % len(items))
            if len(items) < len(arts):
                print(json.dumps({'ok': False, 'error': '草稿篇数不足', 'appmsgid': appid}))
                return

            done = 0
            img_cache = {}
            for i, art in enumerate(arts):
                html = prep(art.get('html') or '', a.base_dir)
                _n = html.count('data-local=')
                if _n:
                    log('第%d篇 上传配图 %d 张' % (i + 1, _n))
                    html = swap_imgs(page, token, html, img_cache, log)
                    html = html.replace('data-local=', 'data-done=')
                    left = html.count('data-done=')
                    if left:
                        log('第%d篇 仍有 %d 张图未转存（保留原样）' % (i + 1, left))
                # 每次重新取句柄：切换篇后左侧列表会重渲染，旧句柄会失效
                cur = page.query_selector_all('.appmsg_item')
                if i >= len(cur):
                    log('第%d篇 找不到卡片，跳过' % (i + 1))
                    continue
                try:
                    cur[i].click(timeout=8000)
                except Exception:
                    page.evaluate("(idx) => { const l = document.querySelectorAll('.appmsg_item'); if (l[idx]) l[idx].click(); }", i)
                page.wait_for_timeout(2600)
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
                page.wait_for_timeout(4000)
                st = page.evaluate("""() => {
                  const ed = [...document.querySelectorAll('.ProseMirror')]
                    .filter(e => e.getBoundingClientRect().height > 60)
                    .sort((a,b)=>b.getBoundingClientRect().height-a.getBoundingClientRect().height)[0];
                  if (!ed) return {ok:false};
                  return {ok: /color|font-size|background/.test(ed.innerHTML),
                          imgs: ed.querySelectorAll('img').length};
                }""") or {}
                if st.get('ok'):
                    done += 1
                if orig == '1':
                    try:
                        hit = page.evaluate("""() => {
                          const cands = [...document.querySelectorAll('.js_original, .original_setting, a, button, span, label')]
                            .filter(e => {
                              const t = (e.textContent || '').trim();
                              return t === '\u58f0\u660e\u539f\u521b' || t === '\u539f\u521b'
                                  || t === '\u672a\u58f0\u660e\u539f\u521b';
                            });
                          if (!cands.length) return 'no-button';
                          const e = cands[0];
                          e.scrollIntoView({block: 'center'});
                          e.click();
                          return 'clicked:' + (e.textContent || '').trim();
                        }""")
                        log('original(%d): %s' % (i + 1, hit))
                        page.wait_for_timeout(1500)
                        page.evaluate("""() => {
                          const b = [...document.querySelectorAll('button, .btn, a')]
                            .filter(e => /\u786e\u5b9a|\u540c\u610f|\u786e\u8ba4/.test((e.textContent || '').trim()));
                          if (b.length) b[0].click();
                        }""")
                        page.wait_for_timeout(1200)
                    except Exception as e:
                        log('original set failed: ' + str(e)[:60])
                log('第%d篇 %s 图片=%s' % (i + 1, 'OK' if st.get('ok') else '样式未生效', st.get('imgs')))

            saved = False
            try:
                page.get_by_text('保存为草稿', exact=False).first.click(timeout=8000)
                saved = True
            except Exception as e:
                log('保存失败: ' + str(e)[:60])
            page.wait_for_timeout(2500)
            log('完成 %d/%d 篇 保存=%s' % (done, len(arts), saved))
            print(json.dumps({'ok': done > 0, 'appmsgid': appid, 'count': done,
                              'saved': saved, 'original': orig}))
        except Exception as e:
            print(json.dumps({'ok': False, 'error': str(e)[:180]}))
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--account', required=True)
    ap.add_argument('--json', required=True)
    ap.add_argument('--base-dir', default='')
    ap.add_argument('--preview', action='store_true')
    ap.add_argument('--original', default='', help='1=original 0=reprint')
    ap.add_argument('--account-name', default='', help='shows which account, for logging')
    run(ap.parse_args())


if __name__ == '__main__':
    main()
