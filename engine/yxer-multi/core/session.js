'use strict';
/**
 * 会话管理：一个账号 = 一个独立 Chrome profile（等价于蚁小二的 Partitions/auth-<uid>）
 * 复用同一浏览器实例，闲置自动回收。
 */
const { Browser, sleep } = require('./cdp');
const { Human } = require('./human');
const { ADAPTERS } = require('../platforms');
const { store, PROFILES } = require('./store');
const { execSync } = require('child_process');


/** 清掉占用本账号 profile 的残留 Chrome（上次任务失败/中断会留下，锁住目录导致下次启动极慢） */
function killStaleChrome(profileDir) {
  if (!profileDir) return 0;
  let killed = 0;
  let out = '';
  try {
    out = execSync('wmic process where "name=\'chrome.exe\'" get ProcessId,CommandLine /format:csv',
      { encoding: 'utf8', timeout: 15000 });
  } catch (e) {
    return 0;
  }
  const needle = String(profileDir).toLowerCase();
  for (const line of String(out).split(/\r?\n/)) {
    const low = line.toLowerCase();
    if (low.indexOf(needle) < 0) continue;
    const m = line.match(/,(\d{2,8})\s*$/);
    if (!m) continue;
    try { execSync('taskkill /PID ' + m[1] + ' /F /T', { stdio: 'ignore', timeout: 8000 }); killed++; } catch (e) {}
  }
  return killed;
}

const IDLE_MS = 10 * 60 * 1000;

class SessionManager {
  constructor() {
    this.sessions = new Map(); // accountId -> {browser, page, human, lastUsed, platform}
  }

  async open(accountId, { headless = false, onLog, binPath = '', onscreen = false } = {}) {
    const acc = store.get(accountId);
    if (!acc) throw new Error('账号不存在: ' + accountId);
    const exist = this.sessions.get(accountId);
    if (exist) {
      // 会话对象还在、浏览器其实已经死了（窗口被关/进程被杀）：清掉重建，
      // 否则会一直复用死会话，点「打开创作者中心」没有任何反应
      const alive = exist.browser && typeof exist.browser.isAlive === 'function'
        ? exist.browser.isAlive() : true;
      if (alive) {
        exist.lastUsed = Date.now();
        if (onscreen && exist.browser && exist.browser.reveal) {
          const ok = await exist.browser.reveal(exist.page).catch(() => false);
          if (ok) return exist;
          // 窗口拉不回来也当作失效，走重建
        } else {
          return exist;
        }
      }
      this.sessions.delete(accountId);
      try { await exist.browser.close(); } catch (e) {}
      killStaleChrome(store.profileDir(accountId));
      await sleep(600);
    }
    const log = onLog || (() => {});

    // 统一走独立 Chrome（每个账号一个 profile 目录），和蚁小二 Partitions/auth-<uid> 等价
    log(`启动独立浏览器环境 ${acc.id}`);
    const profileDir = store.profileDir(accountId);
    // 先清掉可能残留的旧实例：profile 被锁时新浏览器会卡很久才起来
    const stale = killStaleChrome(profileDir);
    if (stale) log('清理残留浏览器进程 ' + stale + ' 个');
    let browser;
    try {
      browser = await Browser.launch({ profileDir, headless, binPath, onscreen });
    } catch (e) {
      log('浏览器启动失败，清理残留进程后重试：' + String(e.message || e).slice(0, 60));
      const n = killStaleChrome(profileDir);
      if (n) log('已清理 ' + n + ' 个残留进程');
      await sleep(1500);
      browser = await Browser.launch({ profileDir, headless, binPath, onscreen });
    }
    const page = await browser.firstPage();

    // 双保险：把加密快照里的 cookie 再注一遍（profile 万一丢过登录态，这里补回来）
    const snap = store.secrets(accountId);
    if (snap && Array.isArray(snap.cookies) && snap.cookies.length) {
      try {
        await page.setCookies(snap.cookies);
      } catch (e) {
        log('cookie 快照注入失败（不影响继续）');
      }
    }

    const human = new Human(page);
    const s = { browser, page, human, account: acc, platform: acc.platform, lastUsed: Date.now(), log };
    this.sessions.set(accountId, s);
    return s;
  }

  async close(accountId) {
    const s = this.sessions.get(accountId);
    if (!s) return;
    this.sessions.delete(accountId);
    if (s.browser) await s.browser.close().catch(() => {});
  }

  async closeAll() {
    for (const id of [...this.sessions.keys()]) await this.close(id);
  }

  reap() {
    const now = Date.now();
    for (const [id, s] of this.sessions) {
      if (s.manual) continue;   // 用户手动打开的后台窗口，不自动关
      if (now - s.lastUsed > IDLE_MS) this.close(id).catch(() => {});
    }
  }

  /** 用现有会话刷新 cookie 快照 */
  async snapshot(accountId) {
    const s = this.sessions.get(accountId);
    if (!s) return;
    try {
      const cookies = await s.page.cookies();
      const ls = await s.page.localStorage().catch(() => null);
      store.add({
        platform: s.account.platform,
        uid: s.account.uid,
        nickname: s.account.nickname,
        avatar: s.account.avatar,
        cookies,
        localStorage: ls,
      });
    } catch {}
  }
}

/**
 * 扫码登录：打开官方登录页，轮询到登录成功即保存账号
 * 全程用户自己在官方页面完成登录（这是不被判定托管的前提）
 */
async function loginFlow(platform, { timeoutMs = 300000, onLog } = {}) {
  const adapter = ADAPTERS[platform];
  if (!adapter) throw new Error('不支持的平台: ' + platform);
  const log = onLog || (() => {});

  let page = null;
  let browser = null;
  let tmpProfile = null;
  let renamed = false;
  tmpProfile = require('path').join(PROFILES, `_login_${platform}_${Date.now()}`);
  // 顺手清掉两小时前的临时登录目录（失败的现场留下来可以接管，但不能无限堆积）
  try {
    const fs0 = require('fs');
    for (const d of fs0.readdirSync(PROFILES)) {
      if (!d.startsWith('_login_')) continue;
      const full = require('path').join(PROFILES, d);
      if (Date.now() - fs0.statSync(full).mtimeMs > 2 * 3600 * 1000) {
        try { fs0.rmSync(full, { recursive: true, force: true }); } catch {}
      }
    }
  } catch {}
  log(`打开 ${adapter.name} 登录页，请在弹出的浏览器窗口里用手机扫码登录`);
  browser = await Browser.launch({ profileDir: tmpProfile, headless: false });
  page = await browser.firstPage();

  try {
    await page.goto(adapter.loginUrl, { timeout: 60000 });
    await sleep(2500);

    // 有快捷登录的持续替他点（页面异步加载，往往要等几秒才出现按钮）
    // 有快捷登录的持续替他点（页面异步加载，往往要等几秒才出现按钮）
    const human = new Human(page);
    let assisted = false;
    let assistTries = 0;

    const t0 = Date.now();
    let lastLog = 0;
    let verifyFails = 0;
    while (Date.now() - t0 < timeoutMs) {
      await sleep(1500);

      if (!assisted && typeof adapter.assistLogin === 'function' && assistTries < 12) {
        assistTries += 1;
        try {
          const hit = await adapter.assistLogin(page, human, log);
          if (hit) { assisted = true; await sleep(2500); }
        } catch {}
        if (!assisted) await sleep(1500);
      }

      const r = await adapter.checkLogin(page).catch(() => ({ ok: false }));
      if (!r.ok) {
        if (Date.now() - lastLog > 20000) { lastLog = Date.now(); log(`等待扫码… ${Math.round((Date.now() - t0) / 1000)}s`); }
        continue;
      }

      log(`检测到登录：${r.nickname || r.uid}`);

      // 1) 等登录 cookie 写完整（扫码刚过时 cookie 还在陆续下发，这时候存 = 存个空壳）
      const required = adapter.requiredCookies || [];
      let cookies = await page.cookies();
      if (required.length) {
        const tc = Date.now();
        let told = 0;
        while (Date.now() - tc < 25000) {
          cookies = await page.cookies();
          const missing = required.filter((n) => !cookies.some((c) => c.name === n));
          if (!missing.length) break;
          if (Date.now() - tc > 3000 && Date.now() - told > 5000) {
            told = Date.now();
            log(`等登录信息写入…（还缺 ${missing.join(' / ')}）`);
          }
          await sleep(1200);
        }
        const still = required.filter((n) => !cookies.some((c) => c.name === n));
        if (still.length) {
          log(`登录信息不完整（缺 ${still.join(' / ')}），再等等`);
          await sleep(2000);
          continue;
        }
      }

      // 2) 复验：只有在页面还不在后台首页时才导航（避免把刚登录好的页面刷掉）
      //    公众号例外：它的 slave_sid 要等页面真正落到带 token 的后台才稳定，
      //    复用登录瞬间的 cookie 会拿到一个"看着已登录、几分钟后失效"的临时态
      const curU = await page.url().catch(() => '');
      const host = (adapter.homeUrl.match(/^https?:\/\/([^/]+)/) || [])[1] || '';
      const mustReload = platform === 'wechat_mp' || (host && !curU.includes(host));
      if (mustReload) {
        await page.goto(adapter.homeUrl, { timeout: 45000 }).catch(() => {});
        await sleep(platform === 'wechat_mp' ? 3500 : 2200);
      }
      const again = await adapter.checkLogin(page).catch(() => ({ ok: false }));
      if (!again.ok) {
        verifyFails += 1;
        log(`复验未通过（第 ${verifyFails} 次），继续等待扫码`);
        if (verifyFails >= 3) throw new Error('登录态一直存不下来，请关掉窗口重新扫码');
        await sleep(2000);
        continue;
      }

      // 3) 确认无误才落盘
      const nick = again.nickname || r.nickname;
      const uid = again.uid || r.uid;
      const avatar = again.avatar || r.avatar;
      log(`登录确认：${nick || uid}`);

      // 关键：把 session cookie（只存内存、关浏览器就没）固化成持久 cookie，
      // 否则 profile 目录搬得再完整，下次启动也是未登录
      cookies = await page.cookies();
      const ephemeral = cookies.filter((c) => c.session);
      if (ephemeral.length) {
        log(`固化 ${ephemeral.length} 条临时 cookie（关浏览器会丢的那种）`);
        for (const c of ephemeral) {
          await page.send('Network.setCookie', {
            name: c.name,
            value: c.value,
            domain: c.domain,
            path: c.path || '/',
            secure: !!c.secure,
            httpOnly: !!c.httpOnly,
            expires: Math.floor(Date.now() / 1000) + 30 * 86400,
          }).catch(() => {});
        }
        await sleep(600);
        cookies = await page.cookies();
      }

      const ls = await page.localStorage().catch(() => null);
      const acc = store.add({ platform, uid, nickname: nick, avatar, cookies, localStorage: ls });
      log(`账号已记录：${acc.nickname || acc.id}（${cookies.length} 条 cookie）`);

      // 外部浏览器模式才需要搬 profile；嵌入模式用独立 partition，cookie 快照已足够
      if (browser) {
        const finalDir = store.profileDir(acc.id);
        const fs = require('fs');
        await browser.close();
        await sleep(800);
        for (let i = 0; i < 5 && !renamed; i++) {
          try {
            if (fs.existsSync(finalDir)) fs.rmSync(finalDir, { recursive: true, force: true });
            fs.renameSync(tmpProfile, finalDir);
            renamed = true;
          } catch (e) {
            log(`迁移登录环境重试 ${i + 1}…`);
            await sleep(700);
          }
        }
        if (!renamed) log('登录环境迁移未成功，cookie 已保存，首次发布会重新建环境');
      }
      return acc;
    }
    throw new Error('登录超时');
  } finally {
    if (browser) { try { await browser.close(); } catch {} }
    // 登录目录不在这里删：万一是"登录了但没认出来"，下次还能接管，别让用户白扫
    // （超过两小时的会在下次登录时自动清理）
  }
}

/** 轮询等登录态就绪：页面加载慢时固定等 2 秒会误判「登录失效」 */
async function waitLogin(adapter, page, log, timeoutMs = 25000) {
  const t0 = Date.now();
  let last = { ok: false };
  let reloaded = false;
  while (Date.now() - t0 < timeoutMs) {
    last = await (typeof adapter.ensureLogin === 'function'
      ? adapter.ensureLogin(page, log || (() => {}))
      : adapter.checkLogin(page)).catch(() => ({ ok: false }));
    if (last && last.ok) return last;
    // 复用会话时页面可能还停在上一单的发布页，刚跳首页就判失效是误判：刷一次再等
    if (!reloaded && Date.now() - t0 > timeoutMs * 0.5) {
      reloaded = true;
      if (log) log('  登录检测没通过，重新加载页面再判一次');
      try { await page.reload(); } catch (e) {}
      await new Promise((r) => setTimeout(r, 2000));
    }
    await new Promise((r) => setTimeout(r, 1500));
  }
  return last;
}

module.exports = { SessionManager, loginFlow, waitLogin };
