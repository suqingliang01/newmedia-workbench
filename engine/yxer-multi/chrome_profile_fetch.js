'use strict';
/**
 * 用「用户自己的 Chrome 登录态」打开链接取内容。
 * 前提：Chrome 已完全退出（否则 profile 被锁）。
 * 用法: node chrome_profile_fetch.js <url>
 * 输出最后一行 JSON: {ok,title,text,videos[],noteType,reason}
 */
const os = require('os');
const path = require('path');
const fs = require('fs');
const { Browser, sleep } = require('./core/cdp');

const URL = process.argv[2];
const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const USER_DATA = path.join(os.homedir(), 'AppData', 'Local', 'Google', 'Chrome', 'User Data');

function out(obj) {
  console.log(JSON.stringify(obj));
}

(async () => {
  if (!URL) return (out({ ok: false, reason: '缺少链接' }), process.exit(0));
  if (!fs.existsSync(CHROME)) return (out({ ok: false, reason: '没找到 Chrome' }), process.exit(0));
  if (!fs.existsSync(USER_DATA)) return (out({ ok: false, reason: '没找到 Chrome 用户目录' }), process.exit(0));
  // profile 被占用时（Chrome 还开着）锁文件会存在
  const lock = path.join(USER_DATA, 'lockfile');
  const singleton = path.join(USER_DATA, 'SingletonLock');
  if (fs.existsSync(singleton)) {
    return (out({ ok: false, reason: 'Chrome 还开着，请先完全退出 Chrome（右下角托盘也退出）再试' }), process.exit(0));
  }

  const media = [];
  let browser;
  try {
    browser = await Browser.launch({ profileDir: USER_DATA, headless: false, binPath: CHROME });
  } catch (e) {
    return (out({ ok: false, reason: '启动 Chrome 失败：' + String(e.message).slice(0, 120) }), process.exit(0));
  }
  try {
    const page = await browser.firstPage();
    try {
      page.on('Network.responseReceived', (p) => {
        const u = (p && p.response && p.response.url) || '';
        if (/sns-video|xhscdn\.com.*\.(mp4|m3u8)/i.test(u)) media.push(u);
      });
    } catch (e) {}
    await page.goto(URL, { timeout: 60000 }).catch(() => {});
    await sleep(8000);
    await page.eval('window.scrollTo(0,400)').catch(() => {});
    await sleep(3000);
    const raw = await page.eval(`(() => {
      const t = (document.body.innerText || '').replace(/\\s+/g, ' ').trim();
      const vids = [...document.querySelectorAll('video')].map((v) => v.src || v.currentSrc || '').filter(Boolean);
      const srcs = [...document.querySelectorAll('source')].map((x) => x.src || '').filter(Boolean);
      return JSON.stringify({ url: location.href, title: document.title, text: t.slice(0, 800), vids, srcs });
    })()`).catch((e) => JSON.stringify({ error: String(e.message).slice(0, 120) }));
    let d = {};
    try { d = JSON.parse(raw); } catch (e) {}
    const videos = [...new Set([].concat(d.vids || [], d.srcs || [], media))].filter(Boolean);
    const bad = /404|sec_/.test(d.url || '') || /页面不见了/.test(d.title || '');
    out({
      ok: !bad && (videos.length > 0 || (d.text || '').length > 80),
      title: d.title || '',
      text: d.text || '',
      videos: videos.slice(0, 6),
      noteType: videos.length ? 'video' : 'note',
      finalUrl: d.url || '',
      reason: bad ? '这条在你的 Chrome 里也跳到了 404/安全验证页' : '',
    });
    await browser.close().catch(() => {});
    process.exit(0);
  } catch (e) {
    out({ ok: false, reason: String(e.message).slice(0, 140) });
    try { await browser.close(); } catch (err) {}
    process.exit(0);
  }
})();
