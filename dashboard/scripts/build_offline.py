#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把在线看板打包成单文件离线版：CSS/JS/数据全部内嵌，双击即可打开。

用途：本地服务没起、端口被占、或者换台电脑只想看一眼数据时，双击这个文件就行。
输出：ql-dashboard/dashboard-offline.html（约 300KB）

用法：python scripts/build_offline.py
"""
import json
import os
import re
import time

BASE = os.path.dirname(os.path.abspath(__file__))   # dashboard/scripts
DASH = os.path.dirname(BASE)                        # dashboard
ROOT = os.path.dirname(DASH)                        # 仓库根（index.html 在这里）
DATA = os.path.join(DASH, 'data')
OUT = os.path.join(DASH, 'dashboard-offline.html')

# 需要内嵌的数据文件（键名与前端 fetch 的相对路径一致）
DATA_FILES = ['data/accounts.json', 'data/index.json', 'data/goals.json', 'data/topics.json']


def read(p):
    with open(p, encoding='utf-8') as f:
        return f.read()


def load_data():
    out = {}
    for rel in DATA_FILES:
        p = os.path.join(ROOT, rel.replace('/', os.sep))
        if not os.path.exists(p):
            continue
        try:
            out[rel] = json.loads(read(p))
        except Exception as e:
            print('  跳过 %s（解析失败：%s）' % (rel, str(e)[:40]))
    return out


def inline_css(html, name):
    """把 <link href="assets/xxx.css?..."> 换成 <style>"""
    p = os.path.join(ROOT, 'assets', name)
    if not os.path.exists(p):
        return html
    css = read(p)
    pat = re.compile(r'<link[^>]*href="assets/%s[^"]*"[^>]*>' % re.escape(name))
    if not pat.search(html):
        return html
    return pat.sub(lambda m: '<style>\n/* %s */\n%s\n</style>' % (name, css), html, count=1)


def inline_js(html, name):
    """把 <script src="assets/xxx.js?..."> 换成内联 <script>"""
    p = os.path.join(ROOT, 'assets', name)
    if not os.path.exists(p):
        return html
    js = read(p).replace('</script>', '<\\/script>')
    pat = re.compile(r'<script[^>]*src="assets/%s[^"]*"[^>]*>\s*</script>' % re.escape(name))
    if not pat.search(html):
        return html
    return pat.sub(lambda m: '<script>\n/* %s */\n%s\n</script>' % (name, js), html, count=1)


def main():
    html = read(os.path.join(ROOT, 'index.html'))
    data = load_data()

    # 1. CSS 内联
    html = inline_css(html, 'style.css')
    html = inline_css(html, 'ui.css')

    # 2. 数据内嵌 + fetch 拦截（必须放在 app.js 之前）
    stamp = time.strftime('%Y-%m-%d %H:%M')
    emb = {
        '__buildTime__': stamp,
        'files': data,
    }
    shim = '''<script>
/* ===== 离线版数据（生成于 %s） ===== */
window.__OFFLINE__ = %s;
(function(){
  var store = window.__OFFLINE__.files || {};
  var nativeFetch = window.fetch;
  window.fetch = function(url){
    try{
      var key = String(url).split('?')[0].replace(/^\\.\\//, '').replace(/^\\//, '');
      if(Object.prototype.hasOwnProperty.call(store, key)){
        return Promise.resolve(new Response(JSON.stringify(store[key]),
          {status:200, headers:{'Content-Type':'application/json'}}));
      }
    }catch(e){}
    return nativeFetch ? nativeFetch.apply(window, arguments) : Promise.reject(new Error('offline'));
  };
})();
</script>''' % (stamp, json.dumps(emb, ensure_ascii=False))
    html = html.replace('</head>', shim + '\n</head>', 1)

    # 3. app.js 内联
    html = inline_js(html, 'app.js')

    # 4. 在侧栏底部加一行"离线快照"说明（放在侧栏里，不遮挡正文）
    badge = ('<div style="font-size:10.5px;color:#b9bfc7;margin-top:5px;'
             'line-height:1.5">离线版 · 生成于 %s</div>') % stamp
    html = html.replace('<div id="footUpdated">—</div>',
                        '<div id="footUpdated">—</div>' + badge, 1)

    with open(OUT, 'w', encoding='utf-8') as f:
        f.write(html)

    kb = os.path.getsize(OUT) / 1024
    print('已生成 %s（%.0f KB）' % (os.path.basename(OUT), kb))
    print('内嵌数据：%s' % '、'.join('%s %d 天' % (k, len(v.get('days', [])))
                                  if k.endswith('index.json') else k for k, v in data.items()))


if __name__ == '__main__':
    main()
