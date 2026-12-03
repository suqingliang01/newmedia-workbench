'use strict';
/**
 * 新开一个独立浏览器窗口（不复用工具里已登录的账号，也不动用户的 Chrome），
 * 让用户自己扫码登录小红书；登录成功后自动打开目标链接并抓取视频地址/正文。
 * 用法: node manual_login_fetch.js <url> [waitSeconds]
 * 输出最后一行: {ok,title,text,videos[],noteType,reason,loggedIn}
 */
const path = require('path');
const fs = require('fs');
const { Browser, sleep } = require('./core/cdp');

const URL = process.argv[2];
const WAIT = Math.max(30, parseInt(process.argv[3] || '180', 10));
const PROFILE = path.join(__dirname, 'profiles', '_manual_login');

function out(o) {
  console.log(JSON.stringify(o));
}

(async () => {
  if (!URL) return (out({ ok: false, reason: '缺少链接' }), process.exit(0));
  fs.mkdirSync(PROFILE, { recursive: true });

  let browser;
  try {
    browser = await Browser.launch({ profileDir: PROFILE, headless: false });
  } catch (e) {
    return (out({ ok: false, reason: '打开浏览器失败：' + String(e.message).slice(0, 120) }), process.exit(0));
  }

  const media = [];
  try {
    const page = await browser.firstPage();
    try {
      page.on('Network.responseReceived', (p) => {
        const u = (p && p.response && p.response.url) || '';
        if (/sns-video|xhscdn\.com.*\.(mp4|m3u8)/i.test(u)) media.push(u);
      });
    } catch (e) {}

    // 先到小红书首页，让用户扫码登录（窗口保持可见）
    await page.goto('https://www.xiaohongshu.com/explore', { timeout: 60000 }).catch(() => {});
    await sleep(2500);
    out({ stage: 'waiting_login', hint: '浏览器已打开，请扫码或登录小红书，登录后会自动继续' });

    const t0 = Date.now();
    let loggedIn = false;
    while (Date.now() - t0 < WAIT * 1000) {
      const ok = await page.eval(`(() => {
        const c = document.cookie || '';
        // 只认真正的登录 cookie（a1 是匿名访客也会有的，不能当登录）
        const hasSess = /web_session=[^;]{8,}/.test(c);
        const hasUser = !!document.querySelector('a[href*="/user/profile"]');
        return (hasSess && hasUser) ? '1' : '';
      })()`).catch(() => '');
      if (ok === '1') {
        loggedIn = true;
        break;
      }
      await sleep(2000);
    }
    if (!loggedIn) {
      out({ ok: false, loggedIn: false, reason: '等登录超时（' + WAIT + ' 秒内没检测到登录）' });
      try { await browser.close(); } catch (e) {}
      return process.exit(0);
    }

    await page.goto(URL, { timeout: 60000 }).catch(() => {});
    await sleep(7000);
    await page.eval('window.scrollTo(0,400)').catch(() => {});
    await sleep(2500);

    const raw = await page.eval(`(() => {
      const t = (document.body.innerText || '').replace(/\\s+/g, ' ').trim();
      const vids = [...document.querySelectorAll('video')].map((v) => v.src || v.currentSrc || '').filter(Boolean);
      const srcs = [...document.querySelectorAll('source')].map((x) => x.src || '').filter(Boolean);
      return JSON.stringify({ url: location.href, title: document.title, text: t.slice(0, 900), vids, srcs });
    })()`).catch((e) => JSON.stringify({ error: String(e.message).slice(0, 120) }));

    let d = {};
    try { d = JSON.parse(raw); } catch (e) {}
    const videos = [...new Set([].concat(d.vids || [], d.srcs || [], media))].filter(Boolean);
    const bad = /404|sec_/.test(d.url || '') || /页面不见了/.test(d.title || '');
    out({
      ok: !bad && (videos.length > 0 || (d.text || '').length > 80),
      loggedIn: true,
      title: d.title || '',
      text: d.text || '',
      videos: videos.slice(0, 6),
      noteType: videos.length ? 'video' : 'note',
      finalUrl: d.url || '',
      reason: bad ? '登录后这条仍然跳 404/安全验证' : '',
    });
    await browser.close().catch(() => {});
    process.exit(0);
  } catch (e) {
    out({ ok: false, reason: String(e.message).slice(0, 140) });
    try { await browser.close(); } catch (err) {}
    process.exit(0);
  }
})();
