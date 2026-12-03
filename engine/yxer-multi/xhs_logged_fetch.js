'use strict';
/**
 * 用已登录的小红书账号浏览器打开笔记，取标题/正文/视频地址。
 * 用法: node xhs_logged_fetch.js <accountId> <url>
 * 输出: 最后一行 JSON {ok,title,text,videos[],noteType}
 */
const { SessionManager } = require('./core/session');
const { sleep } = require('./core/human');

const ACC = process.argv[2];
const URL = process.argv[3];
const VISIBLE = process.argv.indexOf('--visible') >= 0;
const WAIT_VERIFY = (() => {
  const i = process.argv.indexOf('--wait-verify');
  return i > 0 ? Math.max(0, parseInt(process.argv[i + 1], 10) || 60) : 0;
})();

(async () => {
  if (!ACC || !URL) {
    console.log(JSON.stringify({ ok: false, error: 'missing args' }));
    process.exit(0);
  }
  const sm = new SessionManager();
  let s;
  try {
    // 需要看见窗口时，先关掉可能存在的无头会话，否则会复用旧窗口（不弹窗）
    if (VISIBLE) { try { await sm.close(ACC); } catch (e) {} }
    s = await sm.open(ACC, { headless: !VISIBLE, onLog: () => {} });
  } catch (e) {
    console.log(JSON.stringify({ ok: false, error: 'browser open failed: ' + String(e.message).slice(0, 120) }));
    process.exit(0);
  }
  const media = [];
  try {
    s.page.on('Network.responseReceived', (p) => {
      try {
        const u = (p && p.response && p.response.url) || '';
        if (/sns-video|xhscdn\.com.*\.(mp4|m3u8)|\.mp4\?/i.test(u)) media.push(u);
      } catch (e) {}
    });
  } catch (e) {}

  await s.page.goto(URL, { timeout: 60000 }).catch(() => {});
  await sleep(7000);

  // 被 ctx 跳转到 sec_/404（安全验证）时，窗口保持打开让用户手动过验证
  if (WAIT_VERIFY > 0) {
    const t0 = Date.now();
    while (Date.now() - t0 < WAIT_VERIFY * 1000) {
      const cur = await s.page.url().catch(() => '');
      const isNote = /\/explore\/|\/discovery\/item\//.test(cur) && !/\/404|sec_/.test(cur);
      if (isNote) break;
      await sleep(2000);
    }
  }
  // 滚一下触发视频加载
  await s.page.eval(`window.scrollTo(0, 400)`).catch(() => {});
  await sleep(3000);

  const info = await s.page.eval(`(() => {
    const t = (document.body.innerText || '').replace(/\\s+/g, ' ').trim();
    const vids = [...document.querySelectorAll('video')].map((v) => v.src || v.currentSrc || '').filter(Boolean);
    const srcs = [...document.querySelectorAll('source')].map((x) => x.src || '').filter(Boolean);
    const meta = [...document.querySelectorAll('meta[property="og:video"],meta[property="og:video:url"]')].map((m) => m.content || '');
    return JSON.stringify({ url: location.href, title: document.title, text: t.slice(0, 600), vids, srcs, meta });
  })()`).catch((e) => JSON.stringify({ error: String(e.message).slice(0, 120) }));

  let d = {};
  try { d = JSON.parse(info); } catch (e) { d = {}; }
  const videos = [...new Set([].concat(d.vids || [], d.srcs || [], d.meta || [], media))].filter(Boolean);
  const out = {
    ok: !!(videos.length || (d.text && d.text.length > 60)),
    title: d.title || '',
    text: d.text || '',
    videos: videos.slice(0, 6),
    noteType: videos.length ? 'video' : 'note',
    finalUrl: d.url || '',
  };
  console.log(JSON.stringify(out));
  await sm.closeAll().catch(() => {});
  process.exit(0);
})().catch((e) => {
  console.log(JSON.stringify({ ok: false, error: String(e.message).slice(0, 160) }));
  process.exit(0);
});
