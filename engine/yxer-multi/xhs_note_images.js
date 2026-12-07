/**
 * 取小红书笔记的全部原图（给「借鉴」用：下载所有图片 → 识别文字 → 纠错段落化）
 * 用法: node xhs_note_images.js <accountId> <url> [--visible]
 * 输出: 最后一行 JSON {ok,title,desc,author,images[],src,finalUrl} 或 {ok:false,error}
 *
 * 为什么不走 feed 接口：接口要 xsec_token 与 xsec_source 严格匹配，旧选题里的链接
 * 一律返回 300031（当前笔记暂时无法浏览）。已登录浏览器打开页面后，__INITIAL_STATE__
 * 里的 imageList 就是这条笔记的完整原图，不依赖 token 时效。
 */
const path = require('path');
const YXER = path.resolve(__dirname);
const { SessionManager } = require(path.join(YXER, 'core/session'));

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const ACC = process.argv[2] || '';
const URL = process.argv[3] || '';
const VISIBLE = process.argv.indexOf('--visible') >= 0;

function out(o) {
  console.log(JSON.stringify(o));
}

(async () => {
  if (!ACC || !URL) return out({ ok: false, error: 'missing args' });
  const sm = new SessionManager({ profileRoot: path.join(YXER, 'profiles') });
  let s;
  try {
    s = await sm.open(ACC, { headless: !VISIBLE, onLog: () => {} });
  } catch (e) {
    return out({ ok: false, error: 'browser open failed: ' + String(e.message).slice(0, 140) });
  }

  let info = {};
  try {
    await s.page.goto(URL, { timeout: 60000 }).catch(() => {});
    await sleep(6500);
    // 图文笔记首屏只渲染第一张，往下滚一下把懒加载也带上，DOM 兜底时更全
    await s.page.eval('window.scrollTo(0, 600)').catch(() => {});
    await sleep(1500);

    const raw = await s.page.eval(`(() => {
      const res = { url: location.href, title: document.title, images: [], src: '', desc: '', author: '' };
      const clean = (u) => {
        if (!u || typeof u !== 'string') return '';
        if (!/xhscdn\\.com|xiaohongshu\\.com/.test(u)) return '';
        if (/svg|avatar|fe-platform|logo|emoji|icon/i.test(u)) return '';
        return u.replace(/^http:\\/\\//, 'https://');
      };
      const noteId = (location.pathname.match(/\\/explore\\/([0-9a-zA-Z]+)/) || [])[1] || '';
      try {
        const st = window.__INITIAL_STATE__;
        const map = st && st.note && st.note.noteDetailMap;
        if (map) {
          const key = (noteId && map[noteId]) ? noteId : Object.keys(map)[0];
          const card = map[key];
          const n = card && (card.note || card.noteCard);
          if (n) {
            res.title = n.title || res.title;
            res.desc = n.desc || '';
            res.author = (n.user && n.user.nickname) || '';
            const list = n.imageList || n.image_list || [];
            res.images = list.map((x) => clean(
              x.urlDefault || x.url || (x.infoList && x.infoList[0] && x.infoList[0].url) ||
              (x.info_list && x.info_list[0] && x.info_list[0].url) || ''
            )).filter(Boolean);
            if (res.images.length) res.src = 'state';
          }
        }
      } catch (e) {}
      if (!res.images.length) {
        const seen = new Set();
        const dom = [...document.querySelectorAll('img')]
          .map((i) => clean(i.currentSrc || i.src || ''))
          .filter(Boolean)
          .filter((u) => { if (seen.has(u)) return false; seen.add(u); return true; });
        res.images = dom;
        res.src = dom.length ? 'dom' : '';
      }
      return JSON.stringify(res);
    })()`).catch((e) => JSON.stringify({ error: String(e.message).slice(0, 140) }));
    try { info = JSON.parse(raw); } catch (e) { info = { error: 'parse: ' + String(e.message).slice(0, 100) }; }
  } catch (e) {
    info = { error: String(e.message).slice(0, 160) };
  }

  const images = [...new Set((info.images || []).filter(Boolean))].slice(0, 30);
  const notFound = /\/404|sec_/.test(String(info.url || ''));
  out({
    ok: images.length > 0,
    title: String(info.title || '').replace(/ - 小红书$/, ''),
    desc: String(info.desc || ''),
    author: String(info.author || ''),
    images,
    src: info.src || '',
    finalUrl: info.url || '',
    error: images.length ? '' : (notFound ? '链接已失效或被平台拦截（300031）'
      : (info.error || '页面里没有找到图片')),
  });

  await sm.closeAll().catch(() => {});
  process.exit(0);
})();
