'use strict';
/**
 * 本地 HTTP 服务（默认 3210）
 * 给管理界面用，也给外部创作平台用（REST + JSON）
 */
const http = require('http');
const fs = require('fs');
const path = require('path');
const url = require('url');
const { store, PLATFORM_LABEL } = require('./core/store');
const { Publisher } = require('./core/queue');
const { loginFlow, waitLogin } = require('./core/session');
const { ADAPTERS } = require('./platforms');

const publisher = new Publisher();
const PORT = Number(process.env.PORT || 3210);

const loginJobs = new Map(); // jobId -> {status, logs, accountId, error}

function json(res, code, obj) {
  const body = JSON.stringify(obj);
  res.writeHead(code, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Headers': 'content-type',
    'Access-Control-Allow-Methods': 'GET,POST,DELETE,OPTIONS',
  });
  res.end(body);
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let d = '';
    req.on('data', (c) => { d += c; if (d.length > 20 * 1024 * 1024) reject(new Error('body too large')); });
    req.on('end', () => { try { resolve(d ? JSON.parse(d) : {}); } catch (e) { reject(e); } });
    req.on('error', reject);
  });
}

const MIME = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.png': 'image/png', '.svg': 'image/svg+xml' };

const server = http.createServer(async (req, res) => {
  const u = url.parse(req.url, true);
  const p = u.pathname;

  if (req.method === 'OPTIONS') return json(res, 204, {});

  try {
    /* ---------- 状态 ---------- */
    if (p === '/api/state' && req.method === 'GET') {
      return json(res, 200, {
        ok: true,
        platforms: Object.values(ADAPTERS).map((a) => ({ code: a.code, name: a.name })),
        accounts: store.list().map((a) => ({
          ...a,
          platformName: PLATFORM_LABEL[a.platform] || a.platform,
        })),
        tasks: store.tasks.slice(0, 30),
        queue: publisher.state(),
      });
    }

    /* ---------- 登录 ---------- */
    if (p === '/api/login' && req.method === 'POST') {
      const { platform } = await readBody(req);
      if (!ADAPTERS[platform]) return json(res, 400, { ok: false, error: '不支持的平台' });
      const jobId = 'j' + Date.now().toString(36);
      const job = { status: 'running', logs: [], platform, startedAt: Date.now() };
      loginJobs.set(jobId, job);
      loginFlow(platform, {
        onLog: (m) => { job.logs.push(m); console.log('[login]', m); },
      }).then((acc) => {
        job.status = 'success';
        job.accountId = acc.id;
        job.logs.push('已保存账号：' + (acc.nickname || acc.uid));
      }).catch((e) => {
        job.status = 'failed';
        job.error = e.message;
        job.logs.push('失败：' + e.message);
      });
      return json(res, 200, { ok: true, jobId });
    }

    if (p.startsWith('/api/login/') && req.method === 'GET') {
      const id = p.split('/')[3];
      const job = loginJobs.get(id);
      if (!job) return json(res, 404, { ok: false, error: 'job 不存在' });
      return json(res, 200, { ok: true, job });
    }

    /* ---------- 账号 ---------- */
    /* 只关闭浏览器会话，不动账号数据（发布前释放 profile 用） */
    if (p.match(/^\/api\/sessions\/[^/]+\/close$/) && req.method === 'POST') {
      const id = decodeURIComponent(p.split('/')[3]);
      try {
        await publisher.sessions.close(id);
        return json(res, 200, { ok: true });
      } catch (e) {
        return json(res, 200, { ok: false, error: (e && e.message) || '关闭失败' });
      }
    }

    if (p.startsWith('/api/accounts/') && req.method === 'DELETE') {
      const id = decodeURIComponent(p.split('/')[3]);
      await publisher.sessions.close(id).catch(() => {});
      store.remove(id);
      return json(res, 200, { ok: true });
    }

    if (p.match(/^\/api\/accounts\/[^/]+\/check$/) && req.method === 'POST') {
      const id = decodeURIComponent(p.split('/')[3]);
      const acc = store.get(id);
      if (!acc) return json(res, 404, { ok: false, error: '账号不存在' });
      const adapter = ADAPTERS[acc.platform];
      try {
        const s = await publisher.sessions.open(id, { headless: true });
        await s.page.goto(adapter.homeUrl, { timeout: 60000 }).catch(() => {});
        // 页面慢时 2 秒不够，轮询到登录态就绪（最多 25 秒）
        const r = await waitLogin(adapter, s.page, () => {}, 25000);
        store.touch(id, { status: r.ok ? 'ok' : 'expired', lastCheckAt: Date.now() });
        if (r.ok) {
          store.touch(id, { nickname: r.nickname || acc.nickname, avatar: r.avatar || acc.avatar });
          await publisher.sessions.snapshot(id);
        }
        if (!s.manual) await publisher.sessions.close(id);   // 用户手动开的窗口别关
        return json(res, 200, { ok: true, alive: r.ok, nickname: r.nickname });
      } catch (e) {
        return json(res, 200, { ok: true, alive: false, error: e.message });
      }
    }

    /* ---------- 发布 ---------- */
    /* 打开后台：复用该账号已登录的浏览器环境，用户不必再扫一次码 */
    if (p === '/api/open' && req.method === 'POST') {
      const b = await readBody(req);
      const acc = store.get(b.accountId);
      if (!acc) return json(res, 400, { ok: false, error: '账号不存在' });
      const ad = ADAPTERS[acc.platform];
      const target = (ad && ad.homeUrl) || (acc.platform === 'wechat_mp' ? 'https://mp.weixin.qq.com/' : '');
      if (!target) return json(res, 400, { ok: false, error: '这个平台没有后台地址' });
      try {
        const s = await publisher.sessions.open(acc.id, { headless: false, onscreen: true });
        s.manual = true;                     // 手动打开的窗口不参与空闲回收
        s.lastUsed = Date.now();
        await s.page.goto(target, { timeout: 60000 }).catch(() => {});
        await new Promise((r) => setTimeout(r, 1500));
        let cur = target;
        try { cur = await s.page.url(); } catch (e) {}
        return json(res, 200, { ok: true, url: cur });
      } catch (e) {
        return json(res, 500, { ok: false, error: (e && e.message) || '打开失败' });
      }
    }

    if (p === '/api/publish' && req.method === 'POST') {
      const body = await readBody(req);
      const { accountIds, content, options } = body;
      if (!Array.isArray(accountIds) || !accountIds.length) return json(res, 400, { ok: false, error: 'accountIds 不能为空' });
      if (!content) return json(res, 400, { ok: false, error: 'content 不能为空' });
      const bad = accountIds.filter((id) => !store.get(id));
      if (bad.length) return json(res, 400, { ok: false, error: '账号不存在: ' + bad.join(',') });
      const task = publisher.enqueue({ accountIds, content, options });
      if (task && task.duplicate) {
        // 同一内容已在排队/运行：复用原任务，别再造一条
        return json(res, 200, { ok: true, duplicate: true, taskId: task.id });
      }
      return json(res, 200, { ok: true, taskId: task.id, task });
    }

    if (p.match(/^\/api\/tasks\/[^/]+\/cancel$/) && req.method === 'POST') {
      const id = p.split('/')[3];
      const ok = publisher.cancel(id);
      const t = store.tasks.find((x) => x.id === id);
      if (t && t.status === 'running') store.updateTask(id, { status: 'cancelled' });
      return json(res, 200, { ok });
    }

    if (p === '/api/logs' && req.method === 'GET') {
      return json(res, 200, { ok: true, ...publisher.state() });
    }

    /* ---------- 静态 ---------- */
    let file = p === '/' ? '/index.html' : p;
    const abs = path.join(__dirname, 'web', file);
    if (abs.startsWith(path.join(__dirname, 'web')) && fs.existsSync(abs) && fs.statSync(abs).isFile()) {
      res.writeHead(200, { 'Content-Type': MIME[path.extname(abs)] || 'application/octet-stream' });
      return fs.createReadStream(abs).pipe(res);
    }

    json(res, 404, { ok: false, error: 'not found' });
  } catch (e) {
    json(res, 500, { ok: false, error: e.message });
  }
});

server.listen(PORT, '127.0.0.1', () => {
  console.log(`\n  蚁小二复刻版 · 多平台多账号发布引擎`);
  console.log(`  管理界面: http://127.0.0.1:${PORT}\n`);
});

process.on('SIGINT', async () => {
  console.log('\n正在关闭浏览器…');
  await publisher.sessions.closeAll().catch(() => {});
  process.exit(0);
});
