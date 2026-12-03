'use strict';
/**
 * 借用用户 Chrome 的小红书登录态：导出 cookie 存到工具里，供后续抓取注入。
 * 前提：Chrome 已退出（profile 被占用会启动失败）。
 * 用法: node export_chrome_cookies.js
 * 输出: {ok, count, path, reason}
 */
const path = require('path');
const fs = require('fs');
const { Browser, sleep } = require('./core/cdp');

const CHROME = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const USER_DATA = path.join(process.env.USERPROFILE || '', 'AppData', 'Local', 'Google', 'Chrome', 'User Data');
const OUT = path.join(__dirname, 'data', 'xhs_borrow_cookies.json');
const _BR = (process.argv[2] || 'chrome').toLowerCase();
const TMP = path.join(__dirname, 'profiles', _BR === 'edge' ? '_borrow_edge' : '_borrow_tmp');

function out(o) { console.log(JSON.stringify(o)); }

(async () => {
  if (!fs.existsSync(CHROME)) return (out({ ok: false, reason: '没找到 Chrome' }), process.exit(0));
  if (!fs.existsSync(USER_DATA)) return (out({ ok: false, reason: '没找到 Chrome 用户目录' }), process.exit(0));
  if (fs.existsSync(path.join(USER_DATA, 'SingletonLock'))) {
    return (out({ ok: false, reason: 'Chrome 还开着，请先完全退出（含托盘图标）' }), process.exit(0));
  }
  // Chrome 不允许在默认 user-data-dir 上开调试端口，先复制登录态到临时目录再启动
  const copyList = [
    'Local State',
    path.join('Default', 'Preferences'),
    path.join('Default', 'Network', 'Cookies'),
    path.join('Default', 'Local Storage'),
    path.join('Default', 'Session Storage'),
  ];
  try {
    try { fs.rmSync(TMP, { recursive: true, force: true }); } catch (e) {}
    fs.mkdirSync(TMP, { recursive: true });
    for (const rel of copyList) {
      const src = path.join(USER_DATA, rel);
      const dst = path.join(TMP, rel);
      if (!fs.existsSync(src)) continue;
      fs.mkdirSync(path.dirname(dst), { recursive: true });
      fs.cpSync(src, dst, { recursive: true, force: true });
    }
  } catch (e) {
    return (out({ ok: false, reason: '复制登录态失败：' + String(e.message).slice(0, 120) }), process.exit(0));
  }

  let browser;
  try {
    browser = await Browser.launch({ profileDir: TMP, headless: false, binPath: CHROME });
  } catch (e) {
    return (out({ ok: false, reason: '启动 Chrome 失败：' + String(e.message).slice(0, 120) }), process.exit(0));
  }
  try {
    const page = await browser.firstPage();
    await page.goto('https://www.xiaohongshu.com/explore', { timeout: 60000 }).catch(() => {});
    await sleep(5000);
    let b1 = '';
    try { b1 = await page.eval('localStorage.getItem("b1") || ""').catch(() => '') || ''; } catch (e) {}
    const raw = await page.send('Network.getAllCookies', {}).catch(() => null);
    const jars = (raw && raw.cookies) || [];
    const want = jars.filter((c) => /xiaohongshu\.com$/.test(c.domain) || /xiaohongshu\.com/.test(c.domain));
    const simplified = want.map((c) => ({
      name: c.name, value: c.value, domain: c.domain, path: c.path || '/',
      secure: !!c.secure, httpOnly: !!c.httpOnly, sameSite: c.sameSite || 'Lax',
    }));
    const dir = path.dirname(OUT);
    if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(OUT, JSON.stringify(simplified, null, 2), 'utf8');
    const hasSession = simplified.some((c) => c.name === 'web_session' && c.value.length > 8);
    const cookieStr = simplified.map((c) => c.name + '=' + c.value).join('; ');
    out({ ok: simplified.length > 0, count: simplified.length, hasSession, path: OUT,
          cookie: cookieStr, b1 });
    await browser.close().catch(() => {});
    process.exit(0);
  } catch (e) {
    out({ ok: false, reason: String(e.message).slice(0, 140) });
    try { await browser.close(); } catch (err) {}
    process.exit(0);
  }
})();
