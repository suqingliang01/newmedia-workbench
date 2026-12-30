'use strict';
/**
 * 零依赖 CDP 客户端（Node 22 内置 WebSocket）
 * 直接驱动本机 Chrome/Edge，每个页面一条 WebSocket。
 */
const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');
const os = require('os');

const CHROME_CANDIDATES = [
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
];

function findBrowser() {
  for (const p of CHROME_CANDIDATES) if (fs.existsSync(p)) return p;
  throw new Error('未找到 Chrome/Edge');
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function httpJson(url, timeout = 3000) {
  const ac = new AbortController();
  const t = setTimeout(() => ac.abort(), timeout);
  try {
    const r = await fetch(url, { signal: ac.signal });
    return await r.json();
  } finally { clearTimeout(t); }
}

class Page {
  constructor(ws, id) {
    this.ws = ws;
    this.id = id;
    this.seq = 0;
    this.pending = new Map();
    this.listeners = new Map();
    ws.addEventListener('message', (ev) => {
      let msg; try { msg = JSON.parse(ev.data); } catch { return; }
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject, timer } = this.pending.get(msg.id);
        clearTimeout(timer); this.pending.delete(msg.id);
        msg.error ? reject(new Error(msg.error.message + ' ' + JSON.stringify(msg.error.data || ''))) : resolve(msg.result);
      } else if (msg.method) {
        const arr = this.listeners.get(msg.method) || [];
        arr.forEach((fn) => { try { fn(msg.params); } catch (e) {} });
      }
    });
  }

  /** 浏览器进程/连接是否还活着（页面被关、进程被杀都会变 false） */
  isAlive() {
    try {
      return !!(this.ws && this.ws.readyState === 1);
    } catch (e) {
      return false;
    }
  }

  send(method, params = {}, timeout = 30000) {
    const id = ++this.seq;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error('CDP timeout: ' + method)); }, timeout);
      this.pending.set(id, { resolve, reject, timer });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  on(method, fn) {
    const arr = this.listeners.get(method) || [];
    arr.push(fn); this.listeners.set(method, arr);
    return () => { const a = this.listeners.get(method) || []; const i = a.indexOf(fn); if (i >= 0) a.splice(i, 1); };
  }

  once(method, timeout = 30000) {
    return new Promise((resolve, reject) => {
      const off = this.on(method, (p) => { off(); clearTimeout(t); resolve(p); });
      const t = setTimeout(() => { off(); reject(new Error('event timeout: ' + method)); }, timeout);
    });
  }

  async enable() {
    await this.send('Page.enable').catch(() => {});
    await this.send('Runtime.enable').catch(() => {});
    await this.send('DOM.enable').catch(() => {});
    await this.send('Network.enable').catch(() => {});
  }

  async goto(url, { waitLoad = true, timeout = 45000 } = {}) {
    const loaded = waitLoad ? this.once('Page.loadEventFired', timeout).catch(() => null) : null;
    await this.send('Page.navigate', { url });
    if (loaded) await loaded;
    await sleep(300);
  }

  async url() {
    const r = await this.send('Runtime.evaluate', { expression: 'location.href', returnByValue: true });
    return r.result.value;
  }

  /** 在页面上下文执行表达式，返回 JSON 值 */
  async eval(expression, { awaitPromise = true, userGesture = false } = {}) {
    const r = await this.send('Runtime.evaluate', {
      expression, returnByValue: true, awaitPromise, userGesture,
      allowUnsafeEvalBlockedByCSP: true,
    });
    if (r.exceptionDetails) {
      throw new Error('JS: ' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
    }
    return r.result.value;
  }

  async waitFor(expression, { timeout = 30000, interval = 250, label = '' } = {}) {
    const t0 = Date.now();
    while (Date.now() - t0 < timeout) {
      try {
        const v = await this.eval(`(()=>{try{return !!(${expression})}catch(e){return false}})()`);
        if (v) return true;
      } catch {}
      await sleep(interval);
    }
    throw new Error('等待超时' + (label ? '：' + label : '') + ' :: ' + expression.slice(0, 120));
  }

  async title() {
    return this.eval('document.title');
  }

  async cookies() {
    return (await this.send('Network.getCookies', {})).cookies;
  }

  async setCookies(cookies) {
    for (const c of cookies) {
      const p = {
        name: c.name, value: c.value, domain: c.domain, path: c.path || '/',
        secure: !!c.secure, httpOnly: !!c.httpOnly,
        sameSite: c.sameSite === 'no_restriction' ? 'None' : (c.sameSite === 'lax' ? 'Lax' : c.sameSite === 'strict' ? 'Strict' : undefined),
      };
      if (c.expirationDate) p.expires = c.expirationDate;
      try { await this.send('Network.setCookie', p); } catch {}
    }
  }

  async localStorage() {
    return this.eval('JSON.stringify(Object.fromEntries(Object.entries(localStorage)))');
  }

  async screenshot(filePath) {
    const r = await this.send('Page.captureScreenshot', { format: 'png' });
    fs.writeFileSync(filePath, Buffer.from(r.data, 'base64'));
    return filePath;
  }

  async close() {
    try { this.ws.close(); } catch {}
  }
}

class Browser {
  constructor(proc, port, profileDir) {
    this.proc = proc; this.port = port; this.profileDir = profileDir; this.pages = [];
  }

  static async launch({ profileDir, headless = false, port = 0, extraArgs = [], binPath = '', onscreen = false } = {}) {
    if (!profileDir) throw new Error('profileDir required');
    fs.mkdirSync(profileDir, { recursive: true });
    const bin = binPath || findBrowser();
    const args = [
      `--remote-debugging-port=${port}`,
      `--user-data-dir=${profileDir}`,
      '--no-first-run', '--no-default-browser-check',
      '--disable-blink-features=AutomationControlled',
      '--deny-permission-prompts',
      '--hide-crash-restore-bubble',
      '--disable-features=Translate,OptimizationHints,MediaRouter',
      '--lang=zh-CN',
      // 自动化任务：窗口放屏幕外，不抢用户注意力；
      // 用户主动点「打开创作中心」时 onscreen=true，窗口出现在屏幕内供其操作
      ...(headless ? ['--headless=new', '--window-size=1440,900']
        : (onscreen
          ? ['--window-size=1280,860', '--window-position=120,80']
          : ['--window-size=1440,900', '--window-position=-3200,-3200'])),
      ...extraArgs,
      'about:blank',
    ];
    const proc = spawn(bin, args, { stdio: ['ignore', 'pipe', 'pipe'], detached: false });
    let stderrBuf = '';
    proc.stderr.on('data', (d) => { stderrBuf += d.toString(); });
    // 等待 DevTools 端口
    const t0 = Date.now();
    let realPort = port;
    while (Date.now() - t0 < 25000) {
      if (!realPort) {
        const m = stderrBuf.match(/DevTools listening on ws:\/\/127\.0\.0\.1:(\d+)/);
        if (m) realPort = Number(m[1]);
      }
      if (realPort) {
        try {
          const v = await httpJson(`http://127.0.0.1:${realPort}/json/version`, 1000);
          if (v.webSocketDebuggerUrl) {
            const b = new Browser(proc, realPort, profileDir);
            b.version = v;
            return b;
          }
        } catch {}
      }
      await sleep(200);
    }
    try { proc.kill(); } catch {}
    throw new Error('浏览器启动超时\n' + stderrBuf.slice(-500));
  }

  /** 把窗口最小化，避免抢焦点/遮挡用户（失败不影响流程） */
  async quietWindow(page) {
    try {
      const r = await this.httpJson ? null : null;
      const t = await httpJson(`http://127.0.0.1:${this.port}/json/list`, 1500);
      const target = (t || []).find((x) => x.type === 'page');
      if (!target) return false;
      if (page && page.send) {
        const w = await page.send('Browser.getWindowForTarget', { targetId: target.id }).catch(() => null);
        if (w && w.windowId) {
          await page.send('Browser.setWindowBounds', { windowId: w.windowId, bounds: { windowState: 'minimized' } }).catch(() => {});
          return true;
        }
      }
    } catch (e) {}
    return false;
  }

  /** 把窗口移回屏幕内并前置（用户主动要操作时用） */
  async reveal(page) {
    try {
      const list = await httpJson(`http://127.0.0.1:${this.port}/json/list`, 1500);
      const target = (list || []).find((x) => x.type === 'page');
      const w = await this.send('Browser.getWindowForTarget', { targetId: target && target.id })
        .catch(() => null);
      if (w && w.windowId) {
        await this.send('Browser.setWindowBounds', {
          windowId: w.windowId,
          bounds: { windowState: 'normal', left: 120, top: 80, width: 1280, height: 860 },
        }).catch(() => {});
      }
      const pg = page || null;
      if (pg && pg.send) await pg.send('Page.bringToFront', {}).catch(() => {});
      return true;
    } catch (e) {
      return false;
    }
  }

  /** 把窗口恢复到屏幕内但不抢焦点。
   *  预检（填好不发）之后人要接手操作，窗口不能缩在任务栏里；但自动流程不该
   *  把焦点从用户手上抢走，所以这里只改窗口状态，不做 Page.bringToFront。
   */
  async showWindow(page) {
    try {
      const list = await httpJson(`http://127.0.0.1:${this.port}/json/list`, 1500);
      const target = (list || []).find((x) => x.type === 'page');
      const conn = (page && page.send) ? page : null;
      if (!conn) return false;
      let sw = 1280; let sh = 800;
      try {
        const r = await conn.send('Runtime.evaluate', {
          expression: '({w:window.screen.availWidth,h:window.screen.availHeight})',
          returnByValue: true,
        }, 3000);
        const v = r && r.result && r.result.value;
        if (v && v.w > 400 && v.h > 300) { sw = v.w; sh = v.h; }
      } catch (e) {}
      const w = Math.min(sw - 80, Math.max(880, Math.round(sw * 0.88)));
      const h = Math.min(sh - 100, Math.max(600, Math.round(sh * 0.88)));
      const left = Math.max(20, Math.round((sw - w) / 2));
      const top = Math.max(20, Math.round((sh - h) / 2));
      const win = await conn.send('Browser.getWindowForTarget', { targetId: target && target.id })
        .catch(() => null);
      if (!win || !win.windowId) return false;
      const windowId = win.windowId;
      for (let attempt = 1; attempt <= 3; attempt++) {
        await conn.send('Browser.setWindowBounds', {
          windowId, bounds: { windowState: 'normal' },
        }).catch(() => {});
        await sleep(180);
        await conn.send('Browser.setWindowBounds', {
          windowId, bounds: { left, top, width: w, height: h },
        }).catch(() => {});
        await sleep(200);
        const got = await conn.send('Browser.getWindowBounds', { windowId }).catch(() => null);
        const st = got && got.bounds && got.bounds.windowState;
        if (st && st !== 'minimized') return true;
      }
      return false;
    } catch (e) {
      return false;
    }
  }

  async listTargets() {
    return httpJson(`http://127.0.0.1:${this.port}/json/list`);
  }

  /** 新建标签页并返回 Page 句柄 */
  async newPage(url = 'about:blank') {
    const r = await fetch(`http://127.0.0.1:${this.port}/json/new?${encodeURIComponent(url)}`, { method: 'PUT' });
    let info = await r.json().catch(() => null);
    if (!info || !info.webSocketDebuggerUrl) {
      // 某些版本用 GET
      info = await httpJson(`http://127.0.0.1:${this.port}/json/new?${encodeURIComponent(url)}`);
    }
    const ws = new WebSocket(info.webSocketDebuggerUrl);
    await new Promise((res, rej) => { ws.addEventListener('open', res); ws.addEventListener('error', rej); });
    const page = new Page(ws, info.id);
    await page.enable();
    if (url !== 'about:blank') await sleep(200);
    this.pages.push(page);
    return page;
  }

  /** 复用第一个空白页，没有则新建 */
  async firstPage() {
    const list = await this.listTargets();
    const page0 = list.find((t) => t.type === 'page');
    if (page0) {
      const ws = new WebSocket(page0.webSocketDebuggerUrl);
      await new Promise((res, rej) => { ws.addEventListener('open', res); ws.addEventListener('error', rej); });
      const p = new Page(ws, page0.id);
      await p.enable();
      this.pages.push(p);
      return p;
    }
    return this.newPage();
  }

  async close() {
    for (const p of this.pages) { try { p.ws.close(); } catch {} }
    this.pages = [];

    // 优雅关闭：必须走 Browser.close，否则 Chrome 直接被 kill，
    // cookie / localStorage 来不及落盘 —— 表现出来就是"登录态过一会就没了"
    try {
      const v = await httpJson(`http://127.0.0.1:${this.port}/json/version`, 1500);
      if (v && v.webSocketDebuggerUrl) {
        const ws = new WebSocket(v.webSocketDebuggerUrl);
        await new Promise((res) => {
          ws.addEventListener('open', res, { once: true });
          ws.addEventListener('error', res, { once: true });
          setTimeout(res, 1500);
        });
        try { ws.send(JSON.stringify({ id: 1, method: 'Browser.close' })); } catch {}
        await sleep(2000);
        try { ws.close(); } catch {}
      }
    } catch {}

    // 等它自己退，退不掉再强杀
    const t0 = Date.now();
    while (Date.now() - t0 < 5000) {
      if (this.proc.exitCode !== null) break;
      await sleep(200);
    }
    try { if (this.proc.exitCode === null) this.proc.kill(); } catch {}
    await sleep(400);
  }
}

module.exports = { Browser, Page, findBrowser, sleep };
